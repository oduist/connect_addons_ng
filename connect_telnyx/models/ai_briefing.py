"""Short-lived, employee-specific text for a direct assistant transfer."""
from odoo.addons.connect import compat
import json
import re
import secrets
from datetime import datetime, timedelta, timezone

from odoo import api, fields, models
from .utils import callback_url
from odoo.addons.connect.models.call import CALL_END_STATUSES
from odoo.exceptions import AccessError


ADMIN = 'connect.group_admin'
PRIVATE = 'base.group_no_one'
SESSION = re.compile(r'[a-zA-Z0-9_-]{8,100}')
REFERENCE = re.compile(r'[a-zA-Z0-9_-]{32}')
TEMP_FIELDS = {'telnyx_briefing_session', 'telnyx_briefing_data', 'telnyx_briefing_expiry'}
MESSAGE_EVENTS = ('message_history_updated', 'conversation_messages_added')


def speaker_lines(raw):
    """Keep only the most recent utterances. No instructions, images or tool output."""
    if not isinstance(raw, str) or len(raw) > 65536:
        return None
    try:
        messages = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(messages, list):
        return None
    lines = []
    for message in reversed(messages):
        if (not isinstance(message, dict) or message.get('role') not in ('user', 'assistant')
                or any(message.get(key) for key in ('tool_calls', 'function_call', 'tool_call_id'))):
            continue
        content = message.get('content')
        if isinstance(content, list):
            content = ' '.join(part['text'] for part in content if isinstance(part, dict)
                               and part.get('type') in ('text', 'input_text', 'output_text')
                               and isinstance(part.get('text'), str))
        if not isinstance(content, str):
            continue
        content = ' '.join(content.replace('\x00', '').split())
        if content:
            lines.append({'role': message['role'], 'text': content[:320]})
        if len(lines) == 6:
            break
    return lines[::-1]


def event_time(value):
    if not isinstance(value, str) or len(value) > 48:
        return False
    try:
        moment = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if moment.tzinfo is None:
            return False
        return moment.astimezone(timezone.utc).replace(tzinfo=None)
    except (ValueError, OverflowError):
        return False


class Assistant(models.Model):
    _inherit = 'connect.telnyx.ai_assistant'

    live_briefing = fields.Boolean('Show recent dialogue in the web phone', groups=ADMIN,
        help='Only for recorded calls with verified webhooks. Disable private analysis '
             'for the routing company to allow this temporary transfer briefing.')

    @api.model
    def _telnyx_remote_fields(self):
        return super()._telnyx_remote_fields() | {'live_briefing'}

    def _can_send_briefing(self, company):
        self.ensure_one()
        assistant = self.sudo()
        if not (company and assistant.active and not assistant._redaction() and assistant.live_briefing
                and assistant.record_calls and assistant._has_transfer_configuration()):
            return False
        settings = self.env['connect.settings'].sudo().with_company(company)
        return (settings.get_param('telnyx_verify_requests')
                and not settings.get_param('telnyx_private_analysis')
                and settings._telnyx_binding_state() == 'ready')

    def _remote_payload(self):
        payload = super()._remote_payload()
        payload['telephony_settings']['send_message_history_updates'] = bool(
            self._can_send_briefing(self.env.company))
        return payload

    def _briefing_attributes(self):
        # Any opted-in assistant gets a dedicated sink, even when a particular
        # call's company disallows retention. Never feed messages to call status.
        if not self.sudo().live_briefing:
            return {}
        url = self.env['connect.settings'].sudo().get_param('api_url')
        return {'conversationMessagesCallback': callback_url(
            url, 'telnyx/webhook/assistant/%s/history' % self.id),
            'conversationMessagesCallbackMethod': 'POST'}


class Call(models.Model):
    _inherit = 'connect.call'

    telnyx_briefing_data = compat.Json(readonly=True, copy=False, groups=PRIVATE)
    telnyx_briefing_session = fields.Char(readonly=True, index='btree_not_null', copy=False, groups=PRIVATE)
    telnyx_briefing_expiry = fields.Datetime(readonly=True, index='btree_not_null', copy=False, groups=PRIVATE)

    def write(self, vals):
        if not self.env.su and TEMP_FIELDS.intersection(vals):
            raise AccessError('Only a signed Telnyx event can prepare a briefing.')
        ended = vals.get('status') in CALL_END_STATUSES
        result = super().write(vals)
        if ended:
            self.sudo().filtered(lambda call: call.telnyx_briefing_expiry
                                 and not call._telnyx_ai_line_active())._clear_telnyx_briefing()
        return result

    def _clear_telnyx_briefing(self):
        if self:
            self.sudo().write(dict.fromkeys(TEMP_FIELDS, False))

    @api.model
    def _expire_telnyx_briefings(self):
        self.sudo().search([('telnyx_briefing_expiry', '<=', fields.Datetime.now())],
                           limit=500)._clear_telnyx_briefing()

    def _briefing_active(self):
        self.ensure_one()
        call = self.sudo()
        agent = call.telnyx_ai_assistant
        company = call._telnyx_route_company()
        return (call._telnyx_ai_line_active() and call.telnyx_call_sid
                and not call.telnyx_ai_fallback_user and agent
                and agent._can_send_briefing(company)
                and (not call.partner.company_id or call.partner.company_id == company))

    def _briefing_recipients(self):
        call = self.sudo()
        result = {}
        for _label, employee in call.telnyx_ai_assistant._transfer_users():
            if (employee._telnyx_eligible_for_call(call) and employee.telnyx_client_enabled
                    and employee.telnyx_client_username):
                uri = employee._telnyx_credential_uri(employee.telnyx_client_username)
                result[uri] = employee if uri not in result or result[uri] == employee else False
        return result

    def _offer_telnyx_briefing(self, targets, sid):
        """Add a different opaque SIP reference for each actual WebRTC destination."""
        if not self or not targets or not self._telnyx_signed_event():
            return
        call = self.sudo()
        if sid != call.telnyx_call_sid or not call._briefing_active():
            return
        recipients = call._briefing_recipients()
        agent = call.telnyx_ai_assistant
        now = fields.Datetime.now()
        data = call.telnyx_briefing_data or {}
        if data and not call._briefing_matches(data, now):
            return
        data = dict(data or {'assistant': agent.id, 'company': call._telnyx_route_company().id,
                             'sid': sid, 'conversation': call.telnyx_ai_conversation_id})
        offers = {}
        for target in targets:
            employee = recipients.get(target['to'])
            if not employee:
                continue
            key = str(employee.user.id)
            # Several departments can route to the same employee on the first offer.
            ref = offers.get(key) or data.get('offers', {}).get(key) or secrets.token_urlsafe(24)
            offers[key] = ref
            target['to'] = employee._telnyx_credential_uri(
                employee.telnyx_client_username, [('X-Odoo-Brief', ref)])
        if offers:
            data['offers'] = offers
            call.write({'telnyx_briefing_data': data, 'telnyx_briefing_expiry':
                        call.telnyx_briefing_expiry or now + timedelta(seconds=min(agent.time_limit_secs, 3600))})
        elif data.get('offers'):
            call._clear_telnyx_briefing()

    def _briefing_matches(self, data, now):
        return (data and self.telnyx_briefing_expiry and self.telnyx_briefing_expiry > now
                and data['sid'] == self.telnyx_call_sid
                and data['company'] == self._telnyx_route_company().id
                and data['assistant'] == self.telnyx_ai_assistant.id
                and (not data.get('conversation')
                     or data['conversation'] == self.telnyx_ai_conversation_id))

    @api.model
    def _on_telnyx_history(self, assistant_id, params):
        if not self._telnyx_signed_event() or params.get('CallStatus') != 'message_history_updated':
            return False
        sid = params.get('CallSid')
        session = params.get('CallSessionId')
        timestamp = event_time(params.get('Timestamp'))
        now = fields.Datetime.now()
        if (not isinstance(sid, str) or not sid or len(sid) > 256 or not isinstance(session, str)
                or not SESSION.fullmatch(session) or not timestamp
                or abs((timestamp - now).total_seconds()) > 120):
            return False
        call = self.sudo().search([('telnyx_call_sid', '=', sid)], limit=2)
        if (len(call) != 1 or call.telnyx_ai_assistant.id != assistant_id
                or not call.telnyx_ai_conversation_id or not call._briefing_active()
                or call.telnyx_briefing_session not in (False, session)
                or params.get('ConversationId') not in (None, '', call.telnyx_ai_conversation_id)):
            return False
        data = call.telnyx_briefing_data
        stamp = timestamp.isoformat(timespec='microseconds')
        if not call._briefing_matches(data, now) or stamp <= data.get('stamp', ''):
            return False
        lines = speaker_lines(params.get('MessageHistory'))
        if lines is None:
            return False
        # Concurrent updates write the same row. Odoo retries the transaction
        # on serialization failure and evaluates the timestamp again.
        call.write({'telnyx_briefing_session': session, 'telnyx_briefing_data':
                    dict(data, stamp=stamp, lines=lines, conversation=call.telnyx_ai_conversation_id)})
        return True

    @api.model
    def telnyx_read_briefing(self, reference, session):
        """Return speaker text only. No permission on the parent ledger is added."""
        if (not isinstance(reference, str) or not REFERENCE.fullmatch(reference)
                or not isinstance(session, str) or not SESSION.fullmatch(session)
                or not self.env.user.has_group('connect.group_user') or self.env.user.share):
            return []
        now = fields.Datetime.now()
        call = self.sudo().search([('telnyx_briefing_session', '=', session),
                                   ('telnyx_briefing_expiry', '>', now)], limit=2)
        if len(call) != 1 or call._telnyx_route_company() not in self.env.companies:
            return []
        data = call.telnyx_briefing_data
        if (not call._briefing_matches(data, now) or not data.get('conversation')
                or not secrets.compare_digest(reference, data.get('offers', {}).get(str(self.env.uid), ''))
                or not call._briefing_active()
                or not any(emp and emp.user.id == self.env.uid for emp in call._briefing_recipients().values())):
            return []
        return data.get('lines', [])
