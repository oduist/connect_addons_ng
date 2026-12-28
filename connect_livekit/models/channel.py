# -*- coding: utf-8 -*-
import logging

from odoo import api, models

from odoo.addons.connect.models.call import CALL_END_STATUSES
from odoo.addons.connect.models.settings import debug

logger = logging.getLogger(__name__)

# LiveKit participant state → connect.channel status.
LIVEKIT_STATUS_BY_EVENT = {
    'participant_joined': 'in-progress',
    'participant_left': 'completed',
    'participant_connection_aborted': 'failed',
}


# Why an outbound SIP leg ended without a conversation.
LIVEKIT_FAILED_STATUS_BY_REASON = {
    'USER_UNAVAILABLE': 'no-answer',
    'USER_REJECTED': 'busy',
    'SIP_TRUNK_FAILURE': 'failed',
}
# The user canceled the call or the room was closed before the callee answered.
LIVEKIT_FAILED_STATUSES = (
    *LIVEKIT_FAILED_STATUS_BY_REASON.values(), 'canceled')


class Channel(models.Model):
    _inherit = 'connect.channel'

    @api.model
    def _livekit_process_event(self, event):
        """Map a LiveKit participant event to process_channel_event().

        One LiveKit participant is one channel. SIP participants join on
        their ``sip.callID`` attribute so the click-to-call channel created
        by originate_call() is updated instead of duplicated; browser
        participants join on the participant SID.
        """
        etype = event.get('event')
        room = event.get('room') or {}
        participant = event.get('participant') or {}
        room_name = room.get('name') or ''
        attrs = participant.get('attributes') or {}
        identity = participant.get('identity') or ''
        sid = attrs.get('sip.callID') or participant.get('sid')
        if not sid:
            debug(self, 'LiveKit participant event without sid, skipped.')
            return False
        # The recorder is not a party of the call. The agent joins an outbound
        # AI room before the callee and would become the root leg, turning
        # the call into an incoming one without numbers.
        kind = participant.get('kind')
        if kind == 'EGRESS' or (
                kind == 'AGENT' and room_name.startswith('ai-out-')):
            return False
        # A terminal event is final for this participant SID. Replaying a
        # departure would register the same call in chatter twice.
        existing = self.sudo().search([('sid', '=', sid)], limit=1, order='id')
        if existing and existing.status in CALL_END_STATUSES:
            return False
        is_sip = bool(attrs.get('sip.callID')) or (
            participant.get('kind') == 'SIP')
        # A SIP participant of a meeting always dialed in through a DID.
        inbound = room_name.startswith('did-') or (
            is_sip and room_name.startswith('meet-'))
        call = self.env['connect.call'].sudo().search(
            [('livekit_room_name', '=', room_name)], limit=1)
        if (call and call.status in CALL_END_STATUSES
                and room_name.startswith(('did-', 'out-'))
                and all(ch.status in CALL_END_STATUSES for ch in call.channels)):
            return False

        params = {
            'sid': sid,
            'status': LIVEKIT_STATUS_BY_EVENT.get(etype, 'in-progress'),
            'call_type': 'phone',
        }
        if is_sip:
            # sip.phoneNumber is the remote party, sip.trunkPhoneNumber is
            # the DID/caller ID on our side of the trunk.
            phone = attrs.get('sip.phoneNumber') or (
                existing.caller if inbound else existing.called) or ''
            trunk_phone = attrs.get('sip.trunkPhoneNumber') or (
                existing.called if inbound else existing.caller) or ''
            if inbound:
                params.update({
                    'technical_direction': 'inbound',
                    'caller': phone,
                    'called': trunk_phone,
                    'to': trunk_phone,
                })
                number = self.env['connect.livekit.number']._get_number_for_room(
                    room_name)
                others = call.channels.filtered(lambda ch: ch.sid != sid)
                answered = True
                if number.destination == 'user' and number.user:
                    params['called_pbx_user_id'] = number.user.id
                    answered = any(
                        ch.called_pbx_user == number.user
                        and ch.status in ('in-progress', 'completed')
                        for ch in others)
                elif number.destination == 'agent' or room_name.startswith('meet-'):
                    # LiveKit answers the caller when somebody else joins. Two
                    # phone callers answer each other, so a ringing leg counts.
                    answered = any(
                        ch.status in ('ringing', 'in-progress', 'completed')
                        for ch in others)
                if not answered:
                    if etype == 'participant_joined':
                        params['status'] = 'ringing'
                    elif etype == 'participant_left':
                        params['status'] = 'no-answer'
            else:
                # Outbound legs (out-/ai-out- rooms): keep the same values
                # originate_call() wrote so the upsert does not blank them.
                params.update({
                    'technical_direction': 'outbound-api',
                    'caller': trunk_phone,
                    'called': phone,
                    'to': phone,
                })
                if etype == 'participant_left':
                    params['status'] = LIVEKIT_FAILED_STATUS_BY_REASON.get(
                        participant.get('disconnectReason'), params['status'])
                    if (params['status'] == 'completed' and attrs.get(
                            'sip.callStatus') in ('dialing', 'ringing')):
                        # Canceling deletes the room. After a carrier or network
                        # error livekit-sip leaves it as if the call had ended.
                        params['status'] = (
                            'canceled' if participant.get('disconnectReason')
                            in ('ROOM_DELETED', 'ROOM_CLOSED') else 'failed')
                    if params['status'] in LIVEKIT_FAILED_STATUSES:
                        # A browser that left first is already completed and
                        # would hide the unanswered callee.
                        call.channels.filtered(
                            lambda ch: ch.sid != sid and ch.status == 'completed'
                        ).write({'status': params['status'], 'duration': 0})
        else:
            # Browser/web participant: identity is user-<connect_user_id>
            # or guest-<random> (meet page).
            # An inbound browser leg answers the SIP caller. Representing
            # it as another PBX caller would turn this into an internal call.
            # Core copies the destination of outbound child legs to the call.
            params.update({
                'technical_direction': 'outbound-dial' if inbound else 'inbound',
                'caller': '' if inbound else identity,
                'called': identity if inbound else (
                    call.called if room_name.startswith(('out-', 'ai-out-')) else ''),
                'to': room_name,
            })
            if etype == 'participant_left' and room_name.startswith('out-'):
                # A completed browser leg would hide an unanswered callee.
                params['status'] = (
                    call._livekit_failed_status() or params['status'])
            if identity.startswith('user-'):
                try:
                    pbx_user_id = int(identity[5:])
                except ValueError:
                    pbx_user_id = False
                if pbx_user_id and self.env['connect.user'].sudo().browse(
                        pbx_user_id).exists():
                    key = 'called_pbx_user_id' if inbound else 'caller_pbx_user_id'
                    params[key] = pbx_user_id

        # Parent linking: the first channel of the room is the parent of
        # every later participant so all legs roll up into one call.
        if call and call.channels:
            first_sid = call.channels.sorted(key='id')[0].sid
            if first_sid and first_sid != sid:
                params['parent_sid'] = first_sid

        if etype == 'participant_left':
            duration = self._livekit_participant_duration(event, participant)
            if duration is not None:
                # Ringing is not talk time.
                params['duration'] = (
                    duration if params['status'] == 'completed' else 0)

        channel = self.process_channel_event(params)
        if call and not call.channels:
            # An originate result without a SIP ID still pre-creates the call.
            channel.call = call
        return channel

    @api.model
    def _livekit_participant_duration(self, event, participant):
        try:
            joined_at = int(participant.get('joinedAt') or 0)
            left_at = int(event.get('createdAt') or 0)
        except (TypeError, ValueError):
            return None
        if joined_at and left_at and left_at >= joined_at:
            return left_at - joined_at
        return None
