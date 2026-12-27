"""Telnyx TeXML controls for one answered WebRTC channel (ADR-077)."""
from odoo.addons.connect import compat
import logging
import re
from datetime import timedelta
from urllib.parse import quote

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

from .utils import callback_url, has_errors
from odoo.addons.connect.models.call import CALL_END_STATUSES

ADMIN = 'connect.group_admin'
UUID = re.compile(r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}', re.I)
_logger = logging.getLogger(__name__)


def dialed_address(params):
    """Telnyx reports an international To without its domain, which stays in ToSipUri."""
    target = (params.get('To') or '').removeprefix('sip:')
    address = (params.get('ToSipUri') or '').removeprefix('sip:')
    return address if target and address.partition('@')[0] == target else target


class RecordingChannel(models.Model):
    _inherit = 'connect.channel'

    telnyx_capture_policy = fields.Char(groups=ADMIN, readonly=True, copy=False)
    telnyx_browser_callback = fields.Boolean(groups=ADMIN, readonly=True, copy=False)
    telnyx_rtc_uuid = fields.Char(groups=ADMIN, readonly=True, copy=False, index=True)
    telnyx_capture_verified = fields.Boolean(groups=ADMIN, readonly=True, copy=False)
    telnyx_media_closed_at = fields.Datetime(groups=ADMIN, readonly=True, copy=False)
    telnyx_capture_revision = fields.Integer(groups=ADMIN, readonly=True, copy=False)
    telnyx_capture_sid = fields.Char(groups=ADMIN, readonly=True, copy=False)
    telnyx_capture_scopes = compat.Json(groups=ADMIN, readonly=True, copy=False)

    def _telnyx_capture_leg(self, params, *, capture_parent=None):
        if not self:
            return
        vals = {}
        # A recorded policy with no scope means redaction was off. Neither
        # subsequent status events nor a later child can upgrade that request.
        # A status carrying the private consultation code may precede
        # the routing request that identifies the original caller.
        pending_consultation = (not capture_parent and not self.parent_sid and not self.called
                                and '*97*' in (params.get('To') or params.get('Called') or ''))
        if not self.telnyx_capture_policy and not pending_consultation:
            parent = capture_parent or self.parent_channel
            scope = (parent.telnyx_redaction_scope if parent.telnyx_capture_policy
                     else self.env['connect.settings']._redaction())
            if scope and not self.telnyx_redaction_scope:
                vals['telnyx_redaction_scope'] = scope
            vals['telnyx_capture_policy'] = (
                parent.telnyx_capture_policy
                or self.env['connect.settings'].get_param('telnyx_recording_policy') or 'legacy')
        signed = self.env['connect.call']._telnyx_signed_event()
        if signed and params.get('CallStatus') == 'in-progress' and self.status == 'in-progress':
            vals['telnyx_capture_verified'] = True
            rtc_id = params.get('SipHeader_X-RTC-CALLID') or ''
            actor = self.caller_pbx_user
            caller = actor._telnyx_caller(params).removeprefix('sip:').partition('@')[0]
            target = dialed_address(params).partition('@')
            if (not self.telnyx_rtc_uuid and actor and actor.telnyx_client_enabled
                    and actor.telnyx_client_username == caller
                    and self.technical_direction == 'inbound' and not self.parent_sid
                    and actor.telnyx_domain.domain_name == target[2] and UUID.fullmatch(rtc_id)):
                # Only a resolved internal extension can exceed the E.164 limit.
                valid = re.fullmatch(r'\+?[0-9]{1,15}', target[0])
                if re.fullmatch(r'[0-9]{16,18}', target[0]):
                    try:
                        valid = actor._dial_extension(target[0])
                    except ValidationError:
                        # An ambiguous dial plan must not discard the status event.
                        valid = False
                if valid:
                    vals['telnyx_rtc_uuid'] = rtc_id.lower()
        if (self.status in CALL_END_STATUSES and self.telnyx_capture_verified
                and not self.telnyx_media_closed_at and signed and params.get('CallStatus') in CALL_END_STATUSES):
            vals['telnyx_media_closed_at'] = fields.Datetime.now()
        if self.status in CALL_END_STATUSES and self.recording_state in ('starting', 'on', 'stopping'):
            vals['recording_state'] = 'off'
        if vals:
            self.write(vals)

    @api.model
    def _telnyx_recording_leg(self, payload, lock=False):
        return self._telnyx_browser_leg(payload, lock=lock)

    @api.model
    def _telnyx_browser_leg(self, payload, *, lock=False, report=False):
        user = self.env.user
        sid, rtc_id = payload.get('channel_sid'), payload.get('rtc_id')
        if (not (user.has_group('connect.group_user') or user.has_group(ADMIN))
                or bool(sid) == bool(rtc_id) or user.share):
            return self.browse()
        if rtc_id and isinstance(rtc_id, str) and UUID.fullmatch(rtc_id):
            domain = [('telnyx_rtc_uuid', '=', rtc_id.lower()), ('caller_user', '=', user.id)]
        elif sid and isinstance(sid, str) and len(sid) <= 512:
            domain = [('sid', '=', sid)]
        else:
            return self.browse()
        # UUID is a private lookup key. Always check record rules before
        # reading or returning any information about a candidate.
        channel = self.sudo().search(domain, limit=2)
        if len(channel) != 1 or not compat.has_access(self.browse(channel.id), 'read'):
            return self.browse()
        if lock:
            channel._consult_lock()
        call = channel.call
        just_ended = (report and channel.status == 'completed' and channel.telnyx_media_closed_at
                      and channel.telnyx_media_closed_at >= fields.Datetime.now() - timedelta(minutes=2))
        if (not call or not call.telnyx_logged or not compat.has_access(call.with_user(user), 'read')
                or (not just_ended and call.status in CALL_END_STATUSES)
                or (channel.status != 'in-progress' and not just_ended)
                or not channel.telnyx_capture_verified or channel.telnyx_forward_status
                or call.telnyx_ai_conversation_id or call.telnyx_mailbox_sid):
            return self.browse()
        if rtc_id or channel.telnyx_browser_callback:
            employee = channel.caller_pbx_user
            if (channel.caller_user != user or channel.parent_channel
                    or channel.technical_direction != ('inbound' if rtc_id else 'outbound-api')):
                return self.browse()
        else:
            employee = channel.called_pbx_user
            parent = channel.parent_channel
            login = (channel.called or '').removeprefix('sip:').partition('@')[0]
            if (channel.called_user != user or not parent or parent.call != call
                    or (parent.status != 'in-progress' and not (just_ended and parent.status == 'completed'))
                    # Telnyx repeats the direction of the parent on a Dial leg.
                    # A website visitor's parent is created through the API.
                    or channel.technical_direction not in ('inbound', 'outbound-api')
                    or login != employee.telnyx_client_username):
                return self.browse()
        if (not employee or not employee.active or employee.user != user
                or not employee.telnyx_client_enabled or not employee.telnyx_client_username
                or employee.telnyx_practice or employee.user.company_id not in self.env.companies):
            return self.browse()
        return channel

    def _telnyx_capture_snapshot(self):
        if not self:
            return {'state': 'unavailable', 'supported': False}
        policy = self.telnyx_capture_policy
        settings = self.env['connect.settings']
        state = self.recording_state or 'off'
        manual = policy == 'user'
        if not manual:
            if self.parent_channel.recording_state in ('on', 'error'):
                state = self.parent_channel.recording_state
            if state == 'off' and policy == 'mandatory':
                state = 'automatic'
        allow = manual and (
            state in ('on', 'starting', 'stopping', 'error')
            or (settings.get_param('telnyx_recording_policy') == 'user'
                and settings.get_param('telnyx_verify_requests')))
        # A TeXML application can answer WebRTC before Dial even rings the
        # remote party. Starting then can return 200 without producing media.
        if (allow and state == 'off' and not self.parent_channel and not compat.search_count(self, [
                ('call', '=', self.call.id), ('parent_channel', '=', self.id),
                ('status', '=', 'in-progress'), ('telnyx_capture_verified', '=', True),
        ], limit=1)):
            return {'state': 'waiting', 'supported': False}
        return {'supported': bool(allow), 'state': state, 'revision': self.telnyx_capture_revision}

    @api.model
    def _softphone_recording_state_telnyx(self, payload):
        return self._telnyx_recording_leg(payload)._telnyx_capture_snapshot()

    @api.model
    def _softphone_recording_start_telnyx(self, payload):
        return self._telnyx_change_recording(payload, start=True)

    @api.model
    def _softphone_recording_stop_telnyx(self, payload):
        return self._telnyx_change_recording(payload, start=False)

    @api.model
    def _telnyx_change_recording(self, payload, start):
        pending = 'starting' if start else 'stopping'
        with self.env.registry.cursor() as cr:
            worker = api.Environment(cr, self.env.uid, self.env.context)['connect.channel']
            channel = worker._telnyx_recording_leg(payload, lock=True)
            snapshot = channel._telnyx_capture_snapshot()
            if (not snapshot['supported'] or snapshot['state'] != ('off' if start else 'on')
                    or type(payload.get('revision')) is not int
                    or payload['revision'] != channel.telnyx_capture_revision):
                raise UserError('Recording controls have changed. Check the selected phone line.')
            settings = channel.env['connect.settings']
            settings._telnyx_check_binding()
            account = settings.get_param('telnyx_account_sid')
            if not account or not settings.get_param('api_url'):
                raise UserError('Configure the Telnyx account and callback address first.')
            channel_id, sid = channel.id, channel.sid
            revision = channel.telnyx_capture_revision + 1
            previous = channel.telnyx_capture_sid
            if not start and not previous:
                raise UserError('The active recording is unknown.')
            channel.write({'recording_state': pending, 'telnyx_capture_revision': revision,
                           'telnyx_capture_sid': False if start else previous})
            scope = (channel.telnyx_redaction_scope or channel.parent_channel.telnyx_redaction_scope
                     or settings._redaction())
            if start and scope and not channel.telnyx_redaction_scope:
                channel.telnyx_redaction_scope = scope
            callback = callback_url(settings.get_param('api_url'), 'telnyx/webhook/recordingstatus')

        # Another tab or a retried RPC now sees the committed transition.
        path = 'texml/Accounts/{}/Calls/{}/Recordings'.format(quote(account, safe=''), quote(sid, safe=''))
        if start:
            data = {'PlayBeep': 'true', 'RecordingChannels': 'dual', 'RecordingTrack': 'both',
                    'RecordingStatusCallback': callback, 'RecordingStatusCallbackEvent': 'completed',
                    'RecordingStatusCallbackMethod': 'POST'}
            if scope:
                data['RecordingRedaction'] = scope
        else:
            path += '/' + quote(previous, safe='')
            data = {'Status': 'stopped'}
        try:
            result = self.env['connect.settings'].sudo()._telnyx_api_request(
                'POST', path + '.json', payload=data, form=True, timeout=7)
            rid = result.get('sid') or ''
            confirmed = bool(not has_errors(result) and result.get('call_sid') == sid and UUID.fullmatch(rid)
                             and (start or rid == previous)
                             and result.get('status') == ('in-progress' if start else 'stopped'))
        except (UserError, ValueError, TypeError, AttributeError):
            confirmed = False
        if not confirmed:
            _logger.warning('No confirmation of Telnyx recording %s on channel %d', pending, channel_id)

        with self.env.registry.cursor() as cr:
            channel = api.Environment(cr, self.env.uid, self.env.context)['connect.channel'].sudo().browse(channel_id)
            channel._consult_lock()
            if channel.telnyx_capture_revision == revision and channel.recording_state == pending:
                if confirmed:
                    finished = not start or compat.search_count(channel.env['connect.recording'], [
                        ('telnyx_recording_id', '=', rid), ('channel', '=', channel.id)], limit=1)
                    values = {'recording_state': 'off' if finished else 'on', 'telnyx_capture_sid': rid}
                    if start:
                        # The stop confirmation can precede the file callback.
                        # Preserve an explicit False even after another start enables redaction.
                        values['telnyx_capture_scopes'] = {**(channel.telnyx_capture_scopes or {}), rid: scope}
                    channel.write(values)
                else:
                    channel.recording_state = 'error'
            return channel._telnyx_capture_snapshot()

    def _telnyx_recording_event(self, rid, status):
        self.ensure_one()
        if self.telnyx_capture_policy == 'user':
            # A late completion of a previous segment has no authority over
            # a pending start or over another recording on the same line.
            if (rid == self.telnyx_capture_sid and status in ('completed', 'absent')
                    and self.recording_state != 'off'):
                self.recording_state = 'off'
            return
        if status == 'in-progress' and self.status == 'in-progress':
            if self.recording_state == 'error' and self.telnyx_capture_sid == rid:
                # An absent recording has no ledger row to filter late progress.
                return
            self.write({'telnyx_capture_sid': rid, 'recording_state': 'on'})
        elif (not self.telnyx_capture_sid or self.telnyx_capture_sid == rid
              or (status == 'absent' and self.recording_state == 'off')) and status in ('completed', 'absent'):
            if status == 'absent':
                self.write({'telnyx_capture_sid': rid, 'recording_state': 'error'})
            else:
                self.recording_state = 'off'
