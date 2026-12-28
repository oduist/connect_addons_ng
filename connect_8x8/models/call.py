# -*- coding: utf-8 -*-
import logging

from odoo import fields, models, api

from odoo.addons.connect.models.channel import CALL_END_STATUSES
from odoo.addons.connect.models.settings import debug

from .callflow_response import Callflow
from .utils import format_eightx8_debug_payload

logger = logging.getLogger(__name__)

# Session-level error codes 8x8 reports in the VSS errorDetails.
VSS_ERROR_MESSAGES = {
    -2003: 'The callflow Odoo returned was invalid.',
    -2004: 'No coverage available for the requested area.',
    -2005: 'Unable to synthesize text to speech (check the voice profile).',
    -2006: 'Unable to download the file for playback.',
    -2008: 'The source number or caller ID is not whitelisted at 8x8.',
    -2010: 'Trunk capacity exceeded.',
}


class Call(models.Model):
    _inherit = 'connect.call'

    eightx8_session_id = fields.Char(
        string='8x8 Session', readonly=True, copy=False, index=True)
    eightx8_session_status = fields.Char(
        string='8x8 Session Status', readonly=True, copy=False)
    eightx8_last_action = fields.Char(
        string='8x8 Last Action', readonly=True, copy=False)
    # Set when a callflow rendered by Odoo asked 8x8 to record the call;
    # the recording cron then polls the session recordings.
    eightx8_recording_pending = fields.Boolean(
        readonly=True, copy=False, index=True)
    # The cron takes the lowest number first. PostgreSQL sorts NULL last.
    eightx8_recording_attempts = fields.Integer(
        default=0, readonly=True, copy=False)

    # -- VCA dispatch ------------------------------------------------------

    @api.private
    @api.model
    def eightx8_on_call_action(self, payload):
        """Answer a Voice Call Action request with the next callflow.

        ``CALL_RECEIVED`` is a new inbound call: route it by the dialled
        number. ``ACTION_COMPLETED`` continues a flow Odoo started; the
        ``clientActionId`` it echoes names the record and step
        (``user:<id>:dial``, ``callflow:<id>:gather``,
        ``callflow:<id>:ring:<n>``, ``script:<id>``).
        """
        self = self.sudo()
        debug(self, 'On call action: {}'.format(
            format_eightx8_debug_payload(payload)))
        status = (payload.get('callStatus') or '').upper()
        if status == 'CALL_RECEIVED':
            self.on_eightx8_call_status(payload)
            # Keep the logged call when its routing fails.
            with self.env.cr.savepoint():
                return self.env['connect.8x8.number'].route_call(payload)
        # The controller still needs the database to answer with the spoken
        # error when a step fails.
        with self.env.cr.savepoint():
            return self._eightx8_continue_call(payload)

    @api.model
    def _eightx8_continue_call(self, payload):
        """Next callflow for the step named in ``clientActionId``."""
        action_id = payload.get('clientActionId') or ''
        parts = action_id.split(':')
        kind = parts[0] if parts else ''
        rec_id = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        step = parts[2] if len(parts) > 2 else ''
        extra = parts[3] if len(parts) > 3 else ''
        if kind == 'user' and rec_id:
            return self.env['connect.user'].eightx8_on_call_action(
                rec_id, payload)
        if kind == 'callflow' and rec_id:
            callflow = self.env['connect.8x8.callflow']
            if step == 'gather':
                return callflow.gather_action(rec_id, payload)
            if step == 'ring':
                return callflow.ring_action(
                    rec_id, payload, int(extra) if extra.isdigit() else 0)
        # A script or an unknown step: the flow is over.
        flow = Callflow(action_id or None)
        flow.hangup()
        return flow

    # -- VCS ---------------------------------------------------------------

    @api.private
    @api.model
    def on_eightx8_call_status(self, payload):
        """8x8 voice status adapter: map the leg, delegate to core."""
        self = self.sudo()
        channel = self.env['connect.channel'].on_eightx8_call_status(payload)
        if not channel:
            return False
        call_id = self.process_call_event(channel)
        session_id = payload.get('sessionId')
        if channel.call and session_id and \
                channel.call.eightx8_session_id != session_id:
            channel.call.write({'eightx8_session_id': session_id})
        # Desktop notification when a user's phone starts ringing.
        if (channel.call and channel.called_user
                and channel.technical_direction == 'outbound-dial'
                and channel.status == 'initiated'
                and (payload.get('callStatus') or '').upper()
                == 'CALL_INITIATED'):
            channel.eightx8_connect_notify()
        return call_id

    # -- VSS ---------------------------------------------------------------

    @api.model
    def _eightx8_session_legs(self, details):
        """Legs of a session summary, oldest first. Keys are normalised
        case-insensitively (one documented sample uses CallA/CallB)."""
        legs = []
        for key, leg in (details or {}).items():
            if not isinstance(leg, dict):
                continue
            normalised = {}
            for name, value in leg.items():
                normalised[name[0].lower() + name[1:] if name else name] = value
            normalised['_key'] = key.lower()
            legs.append(normalised)
        legs.sort(key=lambda leg: (
            leg.get('initiatedTimestamp') or '', leg.get('_key')))
        return legs

    @api.private
    @api.model
    def on_eightx8_session_summary(self, payload):
        """Apply the Voice Session Summary: final per-leg statuses and
        durations, session errors, recording follow-up."""
        self = self.sudo()
        debug(self, 'On session summary: {}'.format(
            format_eightx8_debug_payload(payload)))
        session_id = payload.get('sessionId')
        if not session_id:
            logger.warning('8x8 session summary without sessionId.')
            return False
        legs = self._eightx8_session_legs(payload.get('details'))
        error_data = None
        if (payload.get('sessionStatus') or '').upper() == 'ERROR' or \
                payload.get('errorDetails'):
            details = payload.get('errorDetails') or {}
            code = details.get('errorCode')
            error_data = {
                'error_code': str(code) if code is not None else 'ERROR',
                'error_message': VSS_ERROR_MESSAGES.get(
                    code, details.get('errorMsg') or 'Session error'),
            }
        Channel = self.env['connect.channel']
        first_sid = legs[0].get('callId') if legs else None
        call = self.browse()
        # The last status event registered the call when every leg had ended.
        # The summary only refines the outcome, so do not post the call again.
        logged = Channel._eightx8_session_channels(session_id)
        registered = bool(logged) and all(
            leg.status in CALL_END_STATUSES for leg in logged) and all(
            leg.get('callId') in logged.mapped('sid') for leg in legs)
        # Without earlier status events the first leg ends before the others
        # are logged. Register the call once, when every leg is known.
        ended = Channel.browse()
        for leg in legs:
            channel = Channel.on_eightx8_session_leg(session_id, leg, first_sid)
            if not channel:
                continue
            if not channel.env.context.get('connect_late_event'):
                ended = ended or channel
            self.process_call_event(
                channel.with_context(connect_late_event=True),
                error_data if channel.sid == first_sid else None)
            call = channel.call or call
        # The session is over. Close the legs the summary does not describe,
        # such as a click-to-call that failed before 8x8 dialled anyone.
        for channel in Channel._eightx8_session_channels(session_id):
            if channel.status in CALL_END_STATUSES:
                continue
            if channel.status == 'in-progress':
                status = 'completed'
            elif error_data:
                status = 'failed'
            else:
                status = ('canceled' if channel.technical_direction == 'inbound'
                          else 'no-answer')
            channel = Channel.process_channel_event(
                {'sid': channel.sid, 'status': status})
            ended = ended or channel
            self.process_call_event(
                channel.with_context(connect_late_event=True), error_data)
            call = call or channel.call
        if ended and not registered:
            self.process_call_event(ended)
        if not call:
            call = self.search(
                [('eightx8_session_id', '=', session_id)], limit=1)
        if call:
            call.write({
                **({'has_error': True, **error_data} if error_data else {}),
                'eightx8_session_id': session_id,
                'eightx8_session_status': payload.get('sessionStatus') or '',
                'eightx8_last_action': payload.get('lastAction') or '',
            })
            if error_data and call.direction == 'outgoing':
                user = call.caller_user
                if user:
                    self.env['connect.settings'].connect_notify(
                        notify_uid=user.id, title='Call Error',
                        message=error_data['error_message'], warning=True)
        return call.id if call else False

    @api.private
    @api.model
    def eightx8_mark_recording_pending(self, session_id):
        """Remember that a callflow asked 8x8 to record this session."""
        if not session_id:
            return False
        call = self.sudo().search(
            [('eightx8_session_id', '=', session_id)], limit=1)
        if not call:
            channel = self.env['connect.channel'].sudo().search(
                [('eightx8_session_id', '=', session_id)], limit=1)
            call = channel.call
        if call and not call.eightx8_recording_pending:
            call.write({'eightx8_recording_pending': True})
        return bool(call)
