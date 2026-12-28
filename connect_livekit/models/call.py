# -*- coding: utf-8 -*-
import logging
from contextlib import contextmanager

from markupsafe import escape

from odoo import api, fields, models

from odoo.addons.connect.models.call import CALL_END_STATUSES
from odoo.addons.connect.models.settings import debug

from .channel import LIVEKIT_FAILED_STATUSES

logger = logging.getLogger(__name__)

# Room-name prefixes tracked in the ledger (ADR-148). Other rooms on the
# same LiveKit server are ignored.
LIVEKIT_ROOM_PREFIXES = ('meet-', 'did-', 'out-', 'ai-out-')
# Advisory lock namespace for room names.
LIVEKIT_ROOM_LOCK = 148


class Call(models.Model):
    _inherit = 'connect.call'

    livekit_room_name = fields.Char(readonly=True, index=True)
    livekit_agent = fields.Many2one(
        'connect.livekit.agent', readonly=True, ondelete='set null')

    @api.model
    def _livekit_is_tracked_room(self, room_name):
        return bool(room_name) and room_name.startswith(LIVEKIT_ROOM_PREFIXES)

    @api.model
    def _livekit_event_room(self, event):
        return ((event.get('room') or {}).get('name')
                or (event.get('egressInfo') or {}).get('roomName') or '')

    @api.model
    def _livekit_lock_room(self, room_name):
        """Hold back the webhooks of a room until this transaction ends."""
        self.env.cr.execute('SELECT pg_advisory_xact_lock(%s, hashtext(%s))',
                            (LIVEKIT_ROOM_LOCK, room_name))

    @contextmanager
    def _livekit_webhook_lock(self, room_name):
        """Serialize the webhooks of a room with each other and with the
        transaction that dials. Otherwise both sides create the call.

        A waiting statement keeps its old snapshot, so take a session lock
        and refresh the snapshot after acquiring it. Commit before unlocking
        to let the next owner see the result.
        """
        cr = self.env.cr
        key = (LIVEKIT_ROOM_LOCK, room_name)
        cr.execute('SELECT pg_advisory_lock(%s, hashtext(%s))', key)
        try:
            cr.commit()
            self.env.cache.invalidate()
            yield
            cr.commit()
        except BaseException:
            # SQL errors leave the transaction unusable, even for the unlock.
            cr.rollback()
            raise
        finally:
            cr.execute('SELECT pg_advisory_unlock(%s, hashtext(%s))', key)

    def _livekit_failed_status(self):
        """Status of an outbound callee that never answered, if any."""
        for leg in self.channels:
            if (leg.technical_direction == 'outbound-api'
                    and leg.status in LIVEKIT_FAILED_STATUSES):
                return leg.status
        return False

    @api.model
    def _on_livekit_webhook(self, event):
        """Dispatch one LiveKit webhook event (parsed JSON body).

        Handlers are idempotent upserts: LiveKit retries failed deliveries
        and events can arrive out of order (participant_joined before
        room_started, upload before egress_ended).
        """
        etype = event.get('event')
        room_name = self._livekit_event_room(event)
        if not self._livekit_is_tracked_room(room_name):
            debug(self, 'LiveKit {} for foreign room "{}" ignored.'.format(
                etype, room_name))
            return False
        if etype in ('participant_joined', 'participant_left',
                     'participant_connection_aborted'):
            channel = self.env['connect.channel']._livekit_process_event(event)
            if channel:
                self._livekit_after_channel_event(room_name, channel, event)
            return True
        if etype == 'room_started':
            self._livekit_on_room_started(event)
            return True
        if etype == 'room_finished':
            self._livekit_on_room_finished(event)
            return True
        if etype in ('egress_started', 'egress_updated', 'egress_ended'):
            self.env['connect.recording']._on_livekit_egress(event)
            return True
        debug(self, 'Unhandled LiveKit event: {}'.format(etype))
        return False

    def _livekit_after_channel_event(self, room_name, channel, event):
        call_id = self.process_call_event(channel)
        if not call_id:
            return
        call = self.sudo().browse(call_id)
        if not call.livekit_room_name:
            call.livekit_room_name = room_name
        if room_name.startswith('meet-'):
            room = self.env['connect.livekit.room'].sudo().search(
                [('room_name', '=', room_name)], limit=1)
            if room:
                if not room.call:
                    room.call = call.id
                if room.partner and not call.partner:
                    call.partner = room.partner
        elif room_name.startswith('did-'):
            self._livekit_notify_did_user(room_name, channel, event)

    def _livekit_notify_did_user(self, room_name, channel, event):
        """Ring (or stop ringing) the destination user's web phone for an
        inbound DID call."""
        number = self.env['connect.livekit.number']._get_number_for_room(
            room_name)
        if not number or number.destination != 'user' or not number.user:
            return
        pbx_user = number.user
        if not pbx_user.user:
            return
        participant = (event.get('participant') or {})
        attrs = participant.get('attributes') or {}
        is_sip = bool(attrs.get('sip.callID')) or (
            participant.get('kind') == 'SIP')
        if not is_sip:
            if (event.get('event') == 'participant_joined'
                    and participant.get('identity') == 'user-{}'.format(
                        pbx_user.id)):
                # Stop the ringing in the user's other browsers. Declining
                # there would end the call that was just answered.
                self.env['bus.bus']._sendone(
                    pbx_user.user.partner_id, 'connect_livekit.call',
                    {'action': 'answered', 'room_name': room_name})
            return
        action = 'ring' if event.get('event') == 'participant_joined' \
            else 'hangup'
        if action == 'ring' and channel.status != 'ringing':
            # A repeated join event of a call that is already answered.
            return
        self.env['bus.bus']._sendone(
            pbx_user.user.partner_id, 'connect_livekit.call', {
                'action': action,
                'room_name': room_name,
                'number': channel.caller,
                'partner_id': channel.partner.id or False,
                'partner_name': channel.partner.name or '',
            })

    @api.model
    def _livekit_apply_agent_transcript(self, agent, payload):
        """Store an AI-agent conversation transcript delivered by the
        worker as a connect.recording (source='livekit-ai').

        The worker supplies the transcript and summary itself, so the
        recording bypasses the core OpenAI pipeline
        (skip_transcription, the Telnyx AI pattern)."""
        room_name = payload.get('room_name') or ''
        channel_sid = payload.get('channel_sid')
        call = self.sudo().search(
            [('livekit_room_name', '=', room_name)], limit=1) \
            if room_name else self.sudo().browse()
        if not call and channel_sid:
            channel = self.env['connect.channel'].sudo().search(
                [('sid', '=', channel_sid)], limit=1)
            call = channel.call
        lines = []
        for message in (payload.get('messages') or []):
            text = (message.get('text') or '').strip()
            if text:
                lines.append('{}: {}'.format(
                    message.get('role') or 'user', text))
        transcript = '\n'.join(lines)
        summary = escape((payload.get('summary') or '').strip())
        vals = {
            'sid': room_name,
            'source': 'livekit-ai',
            'status': 'completed',
            'transcript': transcript,
            'duration': int(payload.get('duration_secs') or 0),
        }
        if summary:
            vals['summary'] = summary
        if call:
            vals.update({
                'call': call.id,
                'channel': call.channels[:1].id,
                'partner': call.partner.id,
                'caller_number': call.caller,
                'called_number': call.called,
            })
        Recording = self.env['connect.recording'].sudo()
        rec = Recording.search(
            [('sid', '=', room_name), ('source', '=', 'livekit-ai')],
            limit=1)
        if rec:
            rec.with_context(tracking_disable=True).write(vals)
        else:
            rec = Recording.with_context(skip_transcription=True).create(
                vals)
        if call:
            # The recording has already copied the summary to the call. Writing
            # it again would post it to the chatter twice.
            call.write({'livekit_agent': agent.id})
        return rec.id

    def _livekit_on_room_started(self, event):
        room_data = event.get('room') or {}
        room_name = room_data.get('name')
        if not room_name or not room_name.startswith('meet-'):
            return
        room = self.env['connect.livekit.room'].sudo().search(
            [('room_name', '=', room_name)], limit=1)
        if room and room.state != 'finished':
            vals = {'state': 'active'}
            if room_data.get('sid'):
                vals['sid'] = room_data['sid']
            room.write(vals)

    def _livekit_on_room_finished(self, event):
        room_name = (event.get('room') or {}).get('name')
        if not room_name:
            return
        if room_name.startswith('meet-'):
            room = self.env['connect.livekit.room'].sudo().search(
                [('room_name', '=', room_name)], limit=1)
            room_sid = (event.get('room') or {}).get('sid')
            if room.sid and room_sid and room.sid != room_sid:
                # A delayed event of the previous session. The room was
                # started again and must stay open.
                return
            if room:
                vals = {'state': 'finished', 'egress_sid': False}
                if room.state != 'finished' and self.env[
                        'connect.livekit.number'].sudo().search_count(
                            [('room', '=', room.id)]):
                    # A dial-in room stays open for the next caller. Its
                    # guest link must work too, unless an admin closed it.
                    vals.update({'state': 'draft', 'sid': False})
                room.write(vals)
        call = self.sudo().search(
            [('livekit_room_name', '=', room_name)], limit=1)
        if not call:
            return
        # Stop a still-ringing web phone when the caller gave up.
        if room_name.startswith('did-'):
            number = self.env['connect.livekit.number']._get_number_for_room(
                room_name)
            if number and number.destination == 'user' and number.user.user:
                self.env['bus.bus']._sendone(
                    number.user.user.partner_id, 'connect_livekit.call',
                    {'action': 'hangup', 'room_name': room_name})
        # Force-close any channel the participant events missed, then run
        # the finalization once so the call registers in the chatter.
        open_channels = call.channels.filtered(
            lambda ch: ch.status not in CALL_END_STATUSES)
        if open_channels:
            missed = open_channels.filtered(
                lambda ch: ch.status == 'ringing' and not ch.parent_channel)
            if missed and not (call.channels - missed).filtered(
                    lambda ch: ch.status in ('in-progress', 'completed')):
                missed.write({'status': 'no-answer'})
            else:
                missed = self.env['connect.channel'].sudo()
            (open_channels - missed).write({
                'status': call._livekit_failed_status() or 'completed'})
            self.process_call_event(open_channels[0])
