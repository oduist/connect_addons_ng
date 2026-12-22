# -*- coding: utf-8 -*-
import logging

from markupsafe import escape

from odoo import fields, models, api, release

from odoo.addons.connect.models.settings import debug

from .utils import format_eightx8_debug_payload, to_e164

logger = logging.getLogger(__name__)

# Voice Call Status (VCS) -> core channel status. CALL_DISCONNECTED is
# refined by _eightx8_disconnected_status(); the session summary (VSS)
# later carries the authoritative per-leg outcome.
VCS_STATUS_MAP = {
    'CALL_INITIATED': 'initiated',
    'CALL_RECEIVED': 'ringing',
    'CALL_CONNECTED': 'in-progress',
    'CALL_DISCONNECTED': 'completed',
}
# Voice Session Summary (VSS) per-leg callStatus -> core channel status.
VSS_STATUS_MAP = {
    'COMPLETED': 'completed',
    'BUSY': 'busy',
    'NO_ANSWER': 'no-answer',
    'FAILED': 'failed',
    'CANCELED': 'canceled',
    'ERROR': 'failed',
}
ANSWERED_STATUSES = ('in-progress', 'completed')


class Channel(models.Model):
    _inherit = 'connect.channel'

    # 8x8 groups call legs into a session; the REST originate answers with
    # the session id only, so the session is the key that ties the
    # pre-created click-to-call leg to its webhooks.
    eightx8_session_id = fields.Char(
        string='8x8 Session', readonly=True, index=True, copy=False)

    # -- session helpers ---------------------------------------------------

    @api.model
    def _eightx8_session_channels(self, session_id):
        if not session_id:
            return self.browse()
        return self.sudo().search(
            [('eightx8_session_id', '=', session_id)], order='id asc')

    @api.model
    def _eightx8_adopt_session_channel(self, session_id, call_id):
        """Rename the placeholder leg created by originate_call (sid =
        session id) to the real call-leg id announced by the first webhook.
        """
        placeholder = self.sudo().search(
            [('sid', '=', session_id)], limit=1)
        if placeholder:
            placeholder.write({'sid': call_id})
            debug(self, 'Channel {} adopted call id {}.'.format(
                placeholder.id, call_id))
        return placeholder

    @api.model
    def _eightx8_bridged_leg_answered(self, session_id, exclude_sid=None):
        """True when a leg of the session other than ``exclude_sid`` was
        answered. The VCA request after a makeCall does not say whether the
        dialled party picked up, so the ledger is consulted instead."""
        for channel in self._eightx8_session_channels(session_id):
            if channel.sid == exclude_sid:
                continue
            if channel.status in ANSWERED_STATUSES:
                return True
        return False

    @api.model
    def _eightx8_called(self, existing, destination):
        """The click-to-call leg stores the real destination; its webhooks
        report the agent's phone as destination, which must not replace
        it in the history."""
        if existing and existing.technical_direction == 'outbound-api' \
                and existing.called:
            return existing.called
        return destination

    # -- webhook adapters --------------------------------------------------

    @api.model
    def on_eightx8_call_status(self, payload, event_type='CALL_STATUS'):
        """8x8 VCA/VCS adapter: map the payload and delegate to core."""
        debug(self, 'On channel status ({}): {}'.format(
            event_type, format_eightx8_debug_payload(payload)))
        generic = self._map_eightx8_payload(payload)
        if not generic:
            return self.browse()
        channel = self.process_channel_event(generic)
        session_id = payload.get('sessionId')
        if session_id and channel.eightx8_session_id != session_id:
            channel.write({'eightx8_session_id': session_id})
        return channel

    def _eightx8_disconnected_status(self, existing, direction, duration):
        """Status of a leg that just disconnected before the summary says
        how it ended: a leg that was never connected did not complete.
        ``callDuration`` counts connected seconds only."""
        if duration or (existing and existing.status in ANSWERED_STATUSES):
            return 'completed'
        return 'canceled' if direction == 'inbound' else 'no-answer'

    def _map_eightx8_payload(self, payload):
        """Map an 8x8 voice event payload to the generic channel dict."""
        call_id = payload.get('callId')
        session_id = payload.get('sessionId')
        if not call_id:
            logger.warning('8x8 voice event without callId: %s', payload)
            return None
        existing = self.sudo().search([('sid', '=', call_id)], limit=1)
        session_channels = self._eightx8_session_channels(session_id)
        if not existing and session_id:
            existing = self._eightx8_adopt_session_channel(session_id, call_id)
        source = to_e164(payload.get('source')) or (existing.caller if existing else '')
        destination = to_e164(payload.get('destination')) or (existing.called if existing else '')
        inbound = (payload.get('callDirection') or '').upper() == 'INBOUND'
        if existing:
            direction = existing.technical_direction
        elif inbound:
            direction = 'inbound'
        elif session_channels:
            direction = 'outbound-dial'
        else:
            direction = 'outbound-api'
        call_status = (payload.get('callStatus') or '').upper()
        duration = int(payload.get('callDuration') or
                       (existing.duration if existing else 0) or 0)
        if call_status == 'CALL_DISCONNECTED':
            status = self._eightx8_disconnected_status(
                existing, direction, int(payload.get('callDuration') or 0))
        else:
            status = VCS_STATUS_MAP.get(call_status) or (
                existing.status if existing else 'initiated')
        data = {
            'sid': call_id,
            'caller': source,
            'called': self._eightx8_called(existing, destination),
            'to': destination,
            'technical_direction': direction,
            'status': status,
            'duration': duration,
            'call_type': 'phone',
        }
        if not existing and session_channels:
            # A bridged leg: child of the first leg of the session.
            data['parent_sid'] = session_channels[0].sid
        if not existing and direction == 'outbound-dial':
            user = self.env['connect.user'].sudo().get_user_by_eightx8_number(
                destination)
            if user:
                data['called_pbx_user_id'] = user.id
        return data

    @api.model
    def on_eightx8_session_leg(self, session_id, leg, first_sid=None):
        """Apply one leg of a Voice Session Summary to the ledger."""
        call_id = leg.get('callId')
        if not call_id:
            return self.browse()
        existing = self.sudo().search([('sid', '=', call_id)], limit=1)
        if not existing and session_id:
            existing = self._eightx8_adopt_session_channel(session_id, call_id)
        inbound = (leg.get('callDirection') or '').upper() == 'INBOUND'
        source = to_e164(leg.get('source')) or (existing.caller if existing else '')
        destination = to_e164(leg.get('destination')) or (existing.called if existing else '')
        if existing:
            direction = existing.technical_direction
        elif inbound:
            direction = 'inbound'
        elif first_sid and first_sid != call_id:
            direction = 'outbound-dial'
        else:
            direction = 'outbound-api'
        status = VSS_STATUS_MAP.get(
            (leg.get('callStatus') or '').upper(), 'completed')
        data = {
            'sid': call_id,
            'caller': source,
            'called': self._eightx8_called(existing, destination),
            'to': destination,
            'technical_direction': direction,
            'status': status,
            'duration': int(leg.get('callDuration') or 0),
            'call_type': 'phone',
        }
        if first_sid and first_sid != call_id:
            data['parent_sid'] = first_sid
        if not existing and direction == 'outbound-dial':
            user = self.env['connect.user'].sudo().get_user_by_eightx8_number(
                destination)
            if user:
                data['called_pbx_user_id'] = user.id
        channel = self.process_channel_event(data)
        if session_id and channel.eightx8_session_id != session_id:
            channel.write({'eightx8_session_id': session_id})
        return channel

    def eightx8_connect_notify(self, title='Connect', sticky=False,
                               warning=False):
        """Notify the called user about an incoming call ringing their
        phone. Dynamic values are escaped: caller id and partner name are
        attacker-controlled and the client renders trusted HTML."""
        self.ensure_one()
        if not self.called_user:
            return False
        caller = escape(self.caller or '')
        caller_avatar = '/web/static/img/placeholder.png'
        if self.partner:
            caller = """
                <p class="text-center"><strong>Partner:</strong>
                <a href='/web#id={}&model={}&view_type=form'>
                    {}
                </a>
                </p>
            """.format(self.partner.id, 'res.partner',
                       escape(self.partner.name or ''))
            caller_avatar = '/web/image/res.partner/{}/image_1024'.format(
                self.partner.id)
        elif self.caller_user:
            caller_avatar = '/web/image/res.users/{}/image_1024'.format(
                self.caller_user.id)
        message = """
        <div class="d-flex align-items-center justify-content-center">
            <div>
                <img style="max-height: 100px; max-width: 100px;"
                        class="rounded-circle"
                        src="{}"/>
            </div>
            <div>
                <p class="text-center">Incoming call</p>
                {}
            </div>
        </div>
        """.format(caller_avatar, caller)
        if release.version_info[0] < 15:
            self.env['bus.bus'].sendone(
                'connect_actions_{}'.format(self.called_user.id),
                {
                    'action': 'notify',
                    'message': message,
                    'title': title,
                    'sticky': sticky,
                    'warning': warning,
                })
        else:
            self.env['bus.bus']._sendone(
                'connect_actions_{}'.format(self.called_user.id),
                'connect_notify',
                {
                    'message': message,
                    'title': title,
                    'sticky': sticky,
                    'warning': warning,
                })
        return True
