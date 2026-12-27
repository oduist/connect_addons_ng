"""Read and hand over one Telnyx conversation without copying its history."""
from odoo.addons.connect import compat
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import re

from odoo import api, fields, models, tools
from odoo.exceptions import AccessError, UserError, ValidationError

from .ai_messaging import ADMIN, PROFILE, identifier, resource
from .ai_results import IDENTIFIER, timestamp
from .message import check_message_destination, text_target
from .utils import complete_page, has_errors


CHANNELS = {'whatsapp': 'WhatsApp', 'whatsapp_chat': 'WhatsApp', 'rcs': 'RCS', 'rcs_chat': 'RCS'}
ADDRESS = re.compile(r'\+[1-9][0-9]{7,14}')
CHAT_RECEIPT = {'telnyx_operator_request', 'telnyx_operator_company', 'telnyx_operator_conversation',
                'telnyx_operator_history'}
STALE = 'The chat has changed or expired. Refresh the conversation before continuing.'


def rows(response):
    if has_errors(response) or not isinstance(response.get('data'), list):
        raise UserError('Telnyx did not return a list of conversations or messages.')
    return response['data']


class Chat(models.Model):
    _inherit = PROFILE

    def action_open_chats(self):
        self._admin()
        if self.state != 'active' or not (self.whatsapp_id or self.rcs_id):
            raise UserError('Connect a WhatsApp or RCS sender first.')
        return {'type': 'ir.actions.client', 'tag': 'connect_telnyx.live_chats',
                'name': 'Assistant chats', 'params': {
                    'profile': self.id, 'name': self.name, 'operatorDomain': self._chat_operator_domain(),
                }}

    def _chat_owner(self, conversation, *, delegated=False):
        # The delegated marker remains recognizable to the profile administrator
        # even if they must revoke the assignment before resuming the assistant.
        actor = 'assigned' if delegated else self.env.uid
        return tools.hmac(self.sudo().env, 'connect.telnyx.operator', (self.id, conversation, actor))

    def _chat_info(self, item, plan):
        if not isinstance(item, dict) or not isinstance(item.get('metadata'), dict):
            return None
        meta = item['metadata']
        sid = item.get('id')
        channel = CHANNELS.get(str(meta.get('telnyx_conversation_channel')))
        customer = meta.get('telnyx_end_user_target')
        sender = meta.get('telnyx_agent_target')
        activity = timestamp(item.get('last_message_at'))
        now = datetime.now(timezone.utc)
        if (not channel or not isinstance(sid, str) or not IDENTIFIER.fullmatch(sid)
                or meta.get('assistant_id') != plan['assistant']
                or any(k in meta and meta[k] != plan['profile'] for k in (
                    'messaging_profile_id', 'telnyx_messaging_profile_id'))
                or any(meta.get(k) for k in ('call_control_id', 'call_leg_id', 'telnyx_call_control_id'))
                or not isinstance(customer, str) or not ADDRESS.fullmatch(customer) or customer == sender
                or not sender or sender != (self.whatsapp_id.number if channel == 'WhatsApp' else plan['rcs'])
                or not activity or not now - timedelta(minutes=self.idle_minutes) < activity <= now + timedelta(seconds=30)):
            return None
        paused = meta.get('ai_disabled', False)
        if paused is False or paused == 'false':
            mode = 'ai'
        elif paused is True or paused == 'true':
            owner = meta.get('odoo_operator')
            if owner == self._chat_owner(sid, delegated=True):
                mode = 'delegated'
            else:
                mode = 'mine' if owner == self._chat_owner(sid) else 'other'
        else:
            return None
        at = activity.isoformat()
        chat = {'id': sid, 'channel': channel, 'sender': sender, 'customer': customer,
                'updated': at, 'mode': mode}
        chat['revision'] = self._chat_revision(chat, plan['assistant'], mode)
        return chat

    def _chat_revision(self, chat, assistant, mode):
        return tools.hmac(self.sudo().env, 'connect.telnyx.chat.revision', (
            self.id, chat['id'], chat['channel'], chat['sender'], chat['customer'],
            assistant, chat['updated'], mode))

    def _chat_candidates(self, settings, plan, sender, customer=None, *, pages=1):
        since = datetime.now(timezone.utc) - timedelta(minutes=self.idle_minutes)
        params = {
            'metadata->assistant_id': 'eq.' + plan['assistant'],
            'metadata->telnyx_agent_target': 'eq.' + sender,
            'last_message_at': 'gte.' + since.isoformat(), 'order': 'last_message_at.desc', 'limit': 50,
        }
        if customer:
            params['metadata->telnyx_end_user_target'] = 'eq.' + customer
        reply = settings._telnyx_api_request('GET', 'ai/conversations', params=params, timeout=8)
        items = rows(reply)
        if customer and (len(items) >= params['limit'] or not complete_page(reply, items)
                         or any(has_errors(item) for item in items)):
            raise UserError('Cannot verify a unique conversation from a partial chat list.')
        found = items[:50]
        for number in range(2, pages + 1):
            if len(items) < params['limit']:
                break
            items = rows(settings._telnyx_api_request(
                'GET', 'ai/conversations', params=dict(params, **{'page[number]': number}), timeout=8))
            found += items[:50]
        return [chat for item in found if (chat := self._chat_info(item, plan))
                and chat['sender'] == sender and (not customer or chat['customer'] == customer)]

    def _lock_chat_profile(self):
        self.ensure_one()
        self.env.cr.execute('SELECT pg_try_advisory_xact_lock(hashtext(%s), %s)', [PROFILE, self.id])
        if not self.env.cr.fetchone()[0]:
            raise UserError('Another operator is updating this profile. Refresh in a moment.')

    def _chat_access(self, *, change=False):
        settings = self._admin()
        if change:
            self._lock_chat_profile()
        plan = self._active_channel(settings, 'whatsapp' if self.whatsapp_id else 'rcs')
        return settings, plan

    def list_assistant_chats(self):
        return self._list_chats()

    def _list_chats(self, *, pages=1):
        settings, plan = self._chat_access()
        found = {}
        for sender in (self.whatsapp_id.number, plan['rcs']):
            if sender:
                for chat in self._chat_candidates(settings, plan, sender, pages=pages):
                    found[chat['id']] = chat
        return sorted(found.values(), key=lambda row: row['updated'], reverse=True)

    def _current_chat(self, settings, plan, conversation, revision=None, *, assignment=None):
        sid = identifier(conversation)
        response = settings._telnyx_api_request('GET', 'ai/conversations/' + sid, timeout=8)
        info = self._chat_info(resource(response, sid), plan)
        if not info or (revision is not None and revision != info['revision']):
            raise UserError(STALE)
        matches = self._chat_candidates(settings, plan, info['sender'], info['customer'])
        matches = [chat for chat in matches if chat['channel'] == info['channel']]
        if len(matches) != 1 or matches[0]['revision'] != info['revision']:
            raise UserError('No unique, current conversation for this address. Check the chat in Telnyx.')
        if assignment is not None:
            if not assignment._matches_chat(self, info):
                raise AccessError('This conversation no longer matches the assignment.')
            info = assignment._operator_view(info)
        return info

    def _chat_messages(self, settings, sid):
        path = 'ai/conversations/%s/messages' % sid

        def page(number):
            return settings._telnyx_api_request('GET', path, params={
                'page[number]': number, 'page[size]': 50}, timeout=8)

        first = page(1)
        messages = rows(first)[:50]
        meta = first.get('meta')
        count = meta.get('total_pages') if isinstance(meta, dict) else None
        if type(count) is not int or not 0 <= count <= 100000:
            raise UserError('Chat history is incomplete. Check this conversation in Telnyx.')
        if count > 1:
            last = rows(page(count))[:50]
            # Read adjacent pages at the recent end. Combining the two extremes
            # can hide the customer's previous turns when the final page is short.
            if count > 2:
                def newest(items):
                    times = (timestamp(item.get('sent_at')) or timestamp(item.get('created_at'))
                             for item in items if isinstance(item, dict))
                    return max(filter(None, times), default=datetime.min.replace(tzinfo=timezone.utc))

                if newest(messages) > newest(last):
                    last = rows(page(2))[:50]
                else:
                    messages = rows(page(count - 1))[:50]
            messages += last
        turns = []
        for turn in messages:
            if not isinstance(turn, dict) or turn.get('role') not in ('user', 'assistant') or turn.get('tool_calls'):
                continue
            body = turn.get('text')
            if not isinstance(body, str) or not body.strip():
                continue
            at = timestamp(turn.get('sent_at')) or timestamp(turn.get('created_at'))
            details = turn.get('metadata')
            operator = isinstance(details, dict) and details.get('odoo_reply') == 'true'
            role = 'operator' if operator and turn['role'] == 'assistant' else turn['role']
            turns.append({'role': role, 'text': body[:2000] + ('…' if len(body) > 2000 else ''),
                          'at': at.isoformat() if at else ''})
        turns.sort(key=lambda t: t['at'])
        return turns[-30:]

    def _chat_reply_keys(self, chat, plan):
        # Ownership changes invalidate the UI revision, but do not start a new
        # turn. Also recognize receipts issued under the old delegated key.
        return [tools.hmac(self.sudo().env, 'connect.telnyx.operator.reply',
                           (self.id, chat['id'], self._chat_revision(chat, plan['assistant'], mode)))
                for mode in ('mine', 'delegated')]

    def read_assistant_chat(self, conversation):
        chat = self._read_chat(conversation)
        chat.update(self._chat_assignee(chat))
        return chat

    def _read_chat(self, conversation, *, assignment=None):
        settings, plan = self._chat_access()
        chat = self._current_chat(settings, plan, conversation, assignment=assignment)
        chat['messages'] = self._chat_messages(settings, chat['id'])
        if chat['mode'] == 'mine':
            receipt = self.env['connect.message'].sudo().search([
                ('telnyx_operator_request', 'in', self._chat_reply_keys(chat, plan))], limit=1)
            if receipt:
                chat['receipt'] = 'sent' if receipt.telnyx_operator_history else 'check'
        return chat

    def set_assistant_chat_mode(self, conversation, revision, mode):
        return self._set_chat_mode(conversation, revision, mode)

    def _set_chat_mode(self, conversation, revision, mode, *, assignment=None):
        if mode not in ('mine', 'ai') or not isinstance(revision, str):
            raise ValidationError('Choose an operator or assistant from the current chat.')
        settings, plan = self._chat_access(change=True)
        chat = self._current_chat(settings, plan, conversation, revision, assignment=assignment)
        admin_release = assignment is None and chat['mode'] == 'delegated' and mode == 'ai'
        if not admin_release and (chat['mode'], mode) not in (('ai', 'mine'), ('mine', 'ai')):
            raise UserError('This conversation is already controlled by another operator.')
        paused = mode == 'mine'
        settings._telnyx_api_request('PUT', 'ai/conversations/' + chat['id'], payload={
            'metadata': {'ai_disabled': 'true' if paused else 'false',
                         'odoo_operator': self._chat_owner(chat['id'], delegated=assignment is not None)
                         if paused else 'released'},
        }, timeout=8)
        current = self._current_chat(settings, plan, chat['id'], assignment=assignment)
        if current['mode'] != mode or any(current[k] != chat[k] for k in ('sender', 'customer', 'channel')):
            raise UserError('Telnyx did not confirm the requested mode. Refresh before replying.')
        return current

    def _chat_payload(self, settings, chat, text):
        sender, customer = chat['sender'], chat['customer']
        if chat['channel'] == 'WhatsApp':
            result = settings._telnyx_api_request(
                'GET', 'whatsapp/phone_numbers/%s/conversation_window' % sender,
                params={'destination_number': customer}, timeout=8)
            window = result.get('data') if isinstance(result, dict) else None
            if (not isinstance(window, dict) or has_errors(result)
                    or window.get('window_active') is not True):
                raise UserError('There is no open WhatsApp service window. Wait for a new customer message.')
            return 'messages/whatsapp', {
                'type': 'WHATSAPP', 'from': sender, 'to': customer,
                'whatsapp_message': {'type': 'text', 'text': {'body': text}},
            }
        return 'messages/rcs', {
            'type': 'RCS', 'agent_id': sender, 'to': customer, 'messaging_profile_id': self.profile_sid,
            'agent_message': {'content_message': {'text': text}},
        }

    def reply_assistant_chat(self, conversation, revision, text):
        return self._reply_chat(conversation, revision, text)

    def _reply_chat(self, conversation, revision, text, *, assignment=None):
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 1500 or not isinstance(revision, str):
            raise ValidationError('Enter an operator reply of up to 1500 characters.')
        settings, plan = self._chat_access(change=True)
        chat = self._current_chat(settings, plan, conversation, revision, assignment=assignment)
        if chat['mode'] != 'mine':
            raise UserError('Take over this chat and wait for confirmation before replying.')
        # One delivery per observed turn, even after a timeout in a second tab.
        keys = self._chat_reply_keys(chat, plan)
        key = keys[0]
        messages = self.env['connect.message'].sudo()
        if compat.search_count(messages, [('telnyx_operator_request', 'in', keys)], limit=1):
            raise UserError('A reply already has a receipt. Check Messages before sending another one.')
        path, payload = self._chat_payload(settings, chat, text.strip())
        self._current_chat(settings, plan, conversation, revision, assignment=assignment)
        receipt_id = messages._reserve_chat_receipt(self.company_id.id, {
            'message_type': chat['channel'], 'from_number': chat['sender'], 'to_number': chat['customer'],
            'sender_user': self.env.uid, 'status': 'unconfirmed', 'body': 'Operator reply',
            'telnyx_operator_request': key, 'telnyx_operator_company': self.company_id.id,
            'telnyx_operator_conversation': conversation,
        }, previous_keys=keys[1:])
        try:
            result = settings._telnyx_api_request('POST', path, payload=payload, idempotency_key=key, timeout=12)
            data = result.get('data') if isinstance(result, dict) else None
            sid = identifier(data.get('id') if isinstance(data, dict) else None)
            if (has_errors(result) or data.get('type', payload['type']) != payload['type']
                    or data.get('messaging_profile_id', self.profile_sid) != self.profile_sid):
                raise UserError('Unexpected message receipt.')
            check_message_destination(data, payload['type'], chat['sender'], chat['customer'])
            messages._confirm_chat_receipt(
                self.company_id.id, receipt_id, key, sid,
                status=text_target(data).get('status', 'sent'), profile=self.profile_sid)
        except UserError:
            return {'status': 'unconfirmed'}
        try:
            # The history endpoint rejected Idempotency-Key on live requests.
            # Its POST is one-shot. The committed delivery receipt blocks resends.
            history = settings._telnyx_api_request(
                'POST', 'ai/conversations/%s/message' % conversation,
                payload={'role': 'assistant', 'name': 'Operator', 'content': text.strip(),
                         'sent_at': datetime.now(timezone.utc).isoformat(),
                         'metadata': {'odoo_reply': 'true', 'message_id': sid}},
                timeout=8)
            if history and has_errors(history):
                raise UserError('Unconfirmed conversation history.')
            messages._confirm_chat_receipt(self.company_id.id, receipt_id, key, sid, history=True)
        except UserError:
            return {'status': 'history_unconfirmed'}
        return {'status': 'sent'}


class OperatorReceipt(models.Model):
    _inherit = 'connect.message'

    telnyx_operator_request = fields.Char(copy=False, readonly=True, index='btree_not_null', groups=ADMIN)
    telnyx_operator_company = fields.Many2one('res.company', copy=False, readonly=True, groups=ADMIN,
                                             ondelete='restrict')
    telnyx_operator_conversation = fields.Char('Operator conversation ID', groups=ADMIN, readonly=True, copy=False)
    telnyx_operator_history = fields.Boolean('Added to assistant history', groups=ADMIN, readonly=True, copy=False)

    @contextmanager
    def _chat_receipt_transaction(self, company):
        # A reply cannot be rolled back at the carrier. Keep its receipt across RPC retries.
        with self.env.registry.cursor() as cr:
            clean = api.Environment(cr, self.env.uid, {'allowed_company_ids': [company]})
            yield clean['connect.message'].sudo()

    @api.model
    def _reserve_chat_receipt(self, company, values, *, previous_keys=()):
        """Caller holds the profile or template wizard lock until after dispatch."""
        key_field = 'telnyx_operator_request' if 'telnyx_operator_request' in values else 'telnyx_whatsapp_request'
        key = values[key_field]
        with self._chat_receipt_transaction(company) as messages:
            # The RPC may have acquired its repeatable-read snapshot before a previous commit.
            if compat.search_count(messages, [(key_field, 'in', [key, *previous_keys])], limit=1):
                raise UserError('This request already has a receipt. Check Messages before trying again.')
            return messages.create(values).id

    @api.model
    def _confirm_chat_receipt(self, company, receipt_id, key, sid, *, conversation=None, history=False,
                              status='sent', profile=None):
        with self._chat_receipt_transaction(company) as messages:
            receipt = messages.browse(receipt_id).exists()
            if (not receipt or receipt.sender_user.id != self.env.uid
                    or (receipt.telnyx_operator_company or receipt.telnyx_whatsapp_company).id != company
                    or (receipt.telnyx_whatsapp_request if conversation else receipt.telnyx_operator_request) != key):
                raise UserError('This message receipt has changed. Check Messages.')
            if history:
                if receipt.message_sid != sid or not receipt.telnyx_operator_request:
                    raise UserError('This conversation receipt has changed.')
                receipt.telnyx_operator_history = True
                return
            if receipt.message_sid or receipt.status != 'unconfirmed':
                raise UserError('The provider ID conflicts with an existing receipt.')
            messages._check_new_receipt(sid)
            updates = {'status': status, 'message_sid': sid}
            if profile:
                updates['telnyx_sms_profile_sid'] = profile
            if conversation:
                updates['telnyx_whatsapp_conversation'] = conversation
            receipt.write(updates)

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su and any(CHAT_RECEIPT.intersection(vals) for vals in vals_list):
            raise AccessError('Only Telnyx can create a chat receipt.')
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su and (CHAT_RECEIPT.intersection(vals)
                                or any(self.sudo().mapped('telnyx_operator_request'))):
            raise AccessError('Operator receipts are read-only.')
        return super().write(vals)
