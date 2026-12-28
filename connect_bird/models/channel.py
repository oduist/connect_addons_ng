# -*- coding: utf-8 -*-
import logging

from odoo import models, api

from odoo.addons.connect.models.settings import debug

logger = logging.getLogger(__name__)

# Bird call statuses and event names -> core (Twilio-style) vocabulary.
# Statuses are normalized (underscores to dashes) before lookup; unknown
# values pass through unchanged.
BIRD_CALL_STATUS_MAP = {
    'accepted': 'initiated',
    'initiated': 'initiated',
    'created': 'initiated',
    'starting': 'initiated',
    'ringing': 'ringing',
    'ongoing': 'in-progress',
    'in-progress': 'in-progress',
    'answered': 'in-progress',
    'completed': 'completed',
    'no-answer': 'no-answer',
    'busy': 'busy',
    'failed': 'failed',
    'cancelled': 'canceled',
    'canceled': 'canceled',
}
# Outcomes of voice_call.ended. An answered call has completed by then, and
# "rejected" or "unknown" calls never connected.
BIRD_CALL_END_STATUS_MAP = {
    'answered': 'completed',
    'completed': 'completed',
    'no-answer': 'no-answer',
    'busy': 'busy',
    'canceled': 'canceled',
}
# Bird still reports a busy number and a caller who hung up as "failed". Only
# the SIP code tells them apart.
BIRD_SIP_END_STATUS_MAP = {
    486: 'busy',
    487: 'canceled',
}


class Channel(models.Model):
    _inherit = 'connect.channel'

    @api.model
    def _get_bird_session_root(self, session_id):
        return self.env['connect.call'].sudo().search(
            [('bird_call_id', '=', session_id)], order='id', limit=1
        ).channels.filtered(lambda leg: not leg.parent_channel).sorted('id')[:1]

    @api.model
    def _bird_leads_session(self, technical_direction, root):
        """An incoming call starts with its inbound leg, but the events of
        the leg to the agent can arrive first."""
        return (technical_direction == 'inbound'
                and root.technical_direction == 'outbound-dial')

    def _link_bird_session(self, session_id):
        """Complete the links that depend on the other legs of the call."""
        self.ensure_one()
        root = session_id and self._get_bird_session_root(session_id)
        if (root and not self.call and not self.parent_channel
                and self._bird_leads_session(self.technical_direction, root)):
            call = root.call
            call.channels.write({'parent_channel': self.id, 'parent_sid': self.sid})
            self.call = call
            call.write({
                'direction': call._determine_direction(self),
                'caller': self.caller_number,
                'called': self.called_number,
                'partner': self.partner.id,
                'caller_pbx_user': self.caller_pbx_user.id,
                'caller_user': self.caller_user.id,
            })
        for leg in self.call.channels | self:
            # The leg to an agent can show our own number as the caller, which
            # may belong to our own company. The first leg knows the contact.
            parent = leg.parent_channel
            if (parent and leg.partner != parent.partner
                    and (leg.called_pbx_user or parent.technical_direction == 'inbound')):
                leg.partner = parent.partner

    @api.model
    def _map_bird_params(self, data, event_type, existing=None):
        """Bird voice event ``data`` -> process_channel_event() params.

        Published shape: bird.com/docs/guides/voice/events.
        """
        call_id = data.get('call_id') or data.get('id')
        caller = data.get('from')
        called = data.get('to')
        action = event_type.split('.')[-1].replace('_', '-')
        status = str(data.get('status') or '').replace('_', '-')
        if action == 'ended':
            status = BIRD_CALL_END_STATUS_MAP.get(status) or (
                status == 'failed'
                and BIRD_SIP_END_STATUS_MAP.get(data.get('sip_response_code'))
                or 'failed')
        elif status:
            status = BIRD_CALL_STATUS_MAP.get(status, status)
        else:
            # Only some event names carry a status: "updated" does not.
            status = BIRD_CALL_STATUS_MAP.get(action)
        duration = data.get('duration')
        # Answered time. The total also counts the ringing.
        duration_ms = data.get('billable_ms')
        if duration_ms is None:
            duration_ms = data.get('duration_ms')
        if duration_ms is not None:
            duration = round(duration_ms / 1000)
        debug(self, 'Bird {} event for {}'.format(event_type, call_id))
        if existing and existing.technical_direction:
            # Keep 'outbound-api' on the leg pre-created by originate_call:
            # process_channel_event overwrites technical_direction on update.
            technical_direction = existing.technical_direction
        elif data.get('direction') in ('inbound', 'incoming'):
            technical_direction = 'inbound'
        else:
            technical_direction = 'outbound-dial'
        params = {
            'sid': call_id,
            'caller': caller,
            'called': (existing.called if existing and technical_direction == 'outbound-api'
                       else called),
            'to': called,
            'technical_direction': technical_direction,
            'status': status,
            # A sparse event must not reset a duration reported earlier.
            'duration': int(duration) if duration not in (None, '') else None,
            'call_type': 'phone',
        }
        parent_sid = (data.get('parent_call_id') or data.get('parent_id')
                      or data.get('origin_call_id'))
        if not parent_sid and data.get('session_id'):
            # Legs of one call only share the session. The first one leads.
            root = self._get_bird_session_root(data['session_id'])
            if (root and root.sid != call_id
                    and not self._bird_leads_session(technical_direction, root)):
                parent_sid = root.sid
        if parent_sid:
            params['parent_sid'] = parent_sid
        # Match the agent leg of inbound calls / callback originates by the
        # agent phone number configured on the Connect user.
        agent = self.env['connect.user'].get_user_by_bird_number(called)
        if agent:
            params['called_pbx_user_id'] = agent.id
        caller_agent = self.env['connect.user'].get_user_by_bird_number(caller)
        if caller_agent:
            params['caller_pbx_user_id'] = caller_agent.id
        return params
