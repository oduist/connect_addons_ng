from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged

from .test_ai_messaging import MessagingCase


@tagged('post_install', '-at_install')
class TestTelnyxOperatorChat(MessagingCase):

    def setUp(self):
        super().setUp()
        self.enable()
        self.writes.clear()
        self.now = datetime.now(timezone.utc)
        self.customer = '+12025550073'
        self.wa_chat = self.chat('conversation-a', 'whatsapp_chat', self.wa.number)
        self.rcs_chat = self.chat('conversation-b', 'rcs_chat', self.rcs.agent_id)
        self.path = 'ai/conversations/conversation-a'
        self.provider['ai/conversations'] = [self.wa_chat, self.rcs_chat]
        self.provider[self.path] = self.wa_chat
        self.provider['ai/conversations/conversation-b'] = self.rcs_chat
        self.provider['ai/conversations/conversation-b/messages'] = [{'role': 'user', 'text': 'Help'}]
        self.provider[self.path + '/messages'] = [
            {'role': 'user', 'text': 'Can I book?', 'sent_at': self.now.isoformat()},
            {'role': 'assistant', 'text': 'Welcome', 'sent_at': (self.now - timedelta(seconds=2)).isoformat()},
            {'role': 'tool', 'text': 'Customer records'},
            {'role': 'assistant', 'text': 'Internal actions', 'tool_calls': [{'id': 'private'}]},
            {'role': 'system', 'text': 'Internal prompt'},
        ]
        self.window = 'whatsapp/phone_numbers/%s/conversation_window' % self.wa.number
        self.provider[self.window] = {'window_active': True}
        self.provider['messages/whatsapp'] = {'id': 'whatsapp-receipt'}
        self.provider['messages/rcs'] = {'id': 'rcs-receipt'}
        self.noop = False
        self.fail_history = False
        self.history_result = {}
        self.enable_receipt_transactions()

    def chat(self, sid, channel, sender):
        return {'id': sid, 'last_message_at': self.now.isoformat(), 'metadata': {
            'assistant_id': self.assistant.sid, 'telnyx_conversation_channel': channel,
            'telnyx_agent_target': sender, 'telnyx_end_user_target': self.customer,
            'messaging_profile_id': self.profile.profile_sid,
        }}

    def carrier(self, method, path, **kwargs):
        if method == 'PUT' and path.startswith('ai/conversations/'):
            self.writes.append((method, path, kwargs['payload']))
            if not self.noop:
                self.provider[path]['metadata'].update(kwargs['payload']['metadata'])
            return {'data': deepcopy(self.provider[path])}
        if method == 'POST' and (path.startswith('messages/') or path.endswith('/message')):
            self.writes.append((method, path, kwargs['payload']))
            if path.endswith('/message'):
                self.assertNotIn('idempotency_key', kwargs)
                if self.fail_history:
                    raise UserError('Delayed response')
                return self.history_result
            self.assertTrue(kwargs['idempotency_key'])
            return {'data': deepcopy(self.provider[path])}
        return super().carrier(method, path, **kwargs)

    def take(self, chat=None):
        sid = (chat or self.wa_chat)['id']
        info = next(c for c in self.profile.list_assistant_chats() if c['id'] == sid)
        return self.profile.set_assistant_chat_mode(sid, info['revision'], 'mine')

    def test_only_live_conversations_on_recognized_senders(self):
        for key, value in (('assistant_id', 'other'), ('telnyx_agent_target', '+12025550079'),
                           ('telnyx_conversation_channel', 'phone_call'), ('telnyx_end_user_target', 'name'),
                           ('messaging_profile_id', 'other-profile'), ('call_control_id', 'voice'),
                           ('ai_disabled', 'unknown')):
            item = deepcopy(self.wa_chat)
            item['id'] = 'unrelated-' + key
            item['metadata'][key] = value
            self.provider['ai/conversations'].append(item)
        self.provider['ai/conversations'].extend([
            dict(self.wa_chat, id='old', last_message_at=(self.now - timedelta(minutes=61)).isoformat()),
            dict(self.wa_chat, id='malformed', last_message_at='today'), {}, None,
        ])
        result = self.profile.list_assistant_chats()
        self.assertEqual({row['id'] for row in result}, {'conversation-a', 'conversation-b'})
        self.assertNotIn('metadata', result[0])
        self.assertNotIn('messages', result[0])

    def test_display_filters_private_turns_and_orders_by_sent_time(self):
        chat = self.profile.read_assistant_chat('conversation-a')
        self.assertEqual([m['text'] for m in chat['messages']], ['Welcome', 'Can I book?'])
        self.assertEqual(chat['mode'], 'ai')
        with self.assertRaises(UserError):
            self.profile.read_assistant_chat('../conversation-a')

    def test_recent_history_spans_a_short_last_page_in_either_order(self):
        turns = [{'role': 'user', 'text': str(i), 'sent_at': (self.now - timedelta(seconds=100 - i)).isoformat()}
                 for i in range(101)]

        def history(method, path, **kwargs):
            if path != self.path + '/messages':
                return self.carrier(method, path, **kwargs)
            start = (kwargs['params']['page[number]'] - 1) * 50
            return {'data': turns[start:start + 50], 'meta': {'total_pages': 3}}

        self.request.side_effect = history
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                if reverse:
                    turns.reverse()
                chat = self.profile.read_assistant_chat('conversation-a')
                self.assertEqual([m['text'] for m in chat['messages']], list(map(str, range(71, 101))))

    def test_foreign_detail_or_second_live_chat_blocks_handover(self):
        self.provider['ai/conversations'].append(dict(self.wa_chat, id='second-chat'))
        with self.assertRaises(UserError):
            self.take()
        self.provider['ai/conversations'].pop()
        self.provider[self.path] = self.rcs_chat
        with self.assertRaises(UserError):
            self.take()
        self.assertFalse(self.writes)

    def test_partial_address_search_blocks_takeover(self):
        info = self.profile.read_assistant_chat('conversation-a')

        def partial(method, path, **kwargs):
            if path == 'ai/conversations':
                return {'data': [self.wa_chat], 'meta': {'total_pages': 2, 'total_results': 2}}
            return self.carrier(method, path, **kwargs)

        self.request.side_effect = partial
        with self.assertRaises(UserError):
            self.profile.set_assistant_chat_mode(info['id'], info['revision'], 'mine')
        self.assertFalse(self.writes)

    def test_error_in_chat_or_window_blocks_delivery(self):
        info = self.take()
        for item in (self.wa_chat, self.provider[self.window]):
            item['errors'] = ['unavailable']
            with self.assertRaises(UserError):
                self.profile.reply_assistant_chat(info['id'], info['revision'], 'Reply')
            item.pop('errors')
        self.assertEqual(len(self.writes), 1)

    def test_chat_search_errors_prevent_receipt_and_delivery_at_both_checks(self):
        info = self.take()
        self.writes.clear()

        def carrier(method, path, **kwargs):
            result = self.carrier(method, path, **kwargs)
            if path == 'ai/conversations' and next(fail):
                (result['data'][0] if nested else result)[key] = ['unavailable']
            return result

        self.request.side_effect = carrier
        messages = self.env['connect.message'].sudo()
        for checks in ((True,), (False, True)):
            for nested in (False, True):
                for key in ('error', 'errors'):
                    fail = iter(checks)
                    with self.assertRaises(UserError):
                        self.profile.reply_assistant_chat(info['id'], info['revision'], 'Reply')
                    self.assertFalse(list(fail))
                    self.assertFalse(messages.search_count([('telnyx_operator_conversation', '=', info['id'])]))
                    self.assertFalse(self.writes)

    def test_sender_errors_prevent_operator_delivery(self):
        chat = self.take()
        sender = 'whatsapp/phone_numbers/' + self.wa.number

        def carrier(method, path, **kwargs):
            result = self.carrier(method, path, **kwargs)
            if path == sender:
                (result['data'] if nested else result)['errors'] = ['unavailable']
            return result

        self.request.side_effect = carrier
        for nested in (False, True):
            with self.assertRaisesRegex(UserError, 'WhatsApp sender'):
                self.profile.reply_assistant_chat(chat['id'], chat['revision'], 'Reply')
        self.assertEqual(len(self.writes), 1)

    def test_provider_must_confirm_local_operator(self):
        self.noop = True
        with self.assertRaisesRegex(UserError, 'did not confirm'):
            self.take()
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(self.writes[0][1], self.path)

    def test_take_then_resume_without_touching_neighbor_or_profile(self):
        info = self.take()
        self.assertEqual(info['mode'], 'mine')
        other = self.profile.list_assistant_chats()
        self.assertEqual(next(row['mode'] for row in other if row['channel'] == 'RCS'), 'ai')
        result = self.profile.set_assistant_chat_mode(info['id'], info['revision'], 'ai')
        self.assertEqual(result['mode'], 'ai')
        self.assertEqual([write[1] for write in self.writes], [self.path, self.path])
        self.assertEqual([write[2]['metadata']['ai_disabled'] for write in self.writes], ['true', 'false'])
        self.assertEqual(self.profile.state, 'active')

    def test_external_operator_and_changed_recipient_block_replies(self):
        chat = self.take()
        original = self.wa_chat['metadata']
        original['odoo_operator'] = 'another-operator'
        other = self.profile.read_assistant_chat(chat['id'])
        self.assertEqual(other['mode'], 'other')
        with self.assertRaises(UserError):
            self.profile.reply_assistant_chat(other['id'], other['revision'], 'Private')
        with self.assertRaises(UserError):
            self.profile.set_assistant_chat_mode(other['id'], other['revision'], 'ai')
        original.update(odoo_operator=self.profile._chat_owner(chat['id']),
                        telnyx_end_user_target='+12025550088')
        with self.assertRaises(UserError):
            self.profile.reply_assistant_chat(chat['id'], chat['revision'], 'Changed address')
        self.assertEqual(len(self.writes), 1)

    def test_window_required_and_ai_mode_never_sends(self):
        chat = self.profile.read_assistant_chat('conversation-a')
        with self.assertRaises(UserError):
            self.profile.reply_assistant_chat(chat['id'], chat['revision'], 'Test')
        chat = self.take()
        self.provider[self.window]['window_active'] = False
        with self.assertRaisesRegex(UserError, 'service window'):
            self.profile.reply_assistant_chat(chat['id'], chat['revision'], 'Test')
        self.assertEqual(self.request.call_args.kwargs['params'], {'destination_number': self.customer})
        self.assertEqual(len(self.writes), 1)

    def test_operator_cannot_claim_calendar_receipt(self):
        chat = self.take()
        messages = self.env['connect.message'].sudo()
        with patch.object(type(messages), '_pending_delivery_target', return_value=(self.customer, False)):
            result = self.profile.reply_assistant_chat(chat['id'], chat['revision'], 'Friday')
        self.assertEqual(result, {'status': 'unconfirmed'})
        self.assertFalse(messages.search([('message_sid', '=', 'whatsapp-receipt')]))
        self.assertFalse(any(path.endswith('/message') for _, path, _ in self.writes))

    def test_single_carrier_error_cannot_confirm_operator_reply(self):
        chat = self.take()
        self.provider['messages/whatsapp']['error'] = 'rejected'
        self.assertEqual(self.profile.reply_assistant_chat(chat['id'], chat['revision'], 'Friday'),
                         {'status': 'unconfirmed'})
        self.assertFalse(any(path.endswith('/message') for _, path, _ in self.writes))

    def test_operator_reply_sent_once_and_appended_without_inference(self):
        chat = self.take()
        text = 'Friday at 10 works.'
        self.assertEqual(self.profile.reply_assistant_chat(chat['id'], chat['revision'], text), {'status': 'sent'})
        with self.assertRaises(UserError):
            self.profile.reply_assistant_chat(chat['id'], chat['revision'], text)
        self.assertEqual([w[1] for w in self.writes], [self.path, 'messages/whatsapp', self.path + '/message'])
        outbound = self.writes[1][2]
        self.assertEqual((outbound['from'], outbound['to']), (self.wa.number, self.customer))
        self.assertEqual(outbound['whatsapp_message']['text']['body'], text)
        self.assertEqual(self.writes[2][2]['content'], text)
        receipt = self.env['connect.message'].sudo().search([('message_sid', '=', 'whatsapp-receipt')])
        self.assertEqual(receipt.telnyx_operator_conversation, chat['id'])
        self.assertEqual(receipt.telnyx_operator_company, self.env.company)
        self.assertTrue(receipt.telnyx_operator_history)
        self.assertNotIn(text, receipt.body)
        self.assertEqual(self.profile.read_assistant_chat(chat['id'])['receipt'], 'sent')
        self.wa_chat['last_message_at'] = (self.now + timedelta(seconds=1)).isoformat()
        self.assertNotIn('receipt', self.profile.read_assistant_chat(chat['id']))

    def test_rcs_same_agent_no_fallback(self):
        chat = self.take(self.rcs_chat)
        self.provider['messages/rcs'].update({
            'record_type': 'message', 'direction': 'outbound', 'from': {'agent_id': self.rcs.agent_id},
            'to': [{'phone_number': self.customer, 'status': 'queued'}],
        })
        self.profile.reply_assistant_chat(chat['id'], chat['revision'], 'RCS only')
        receipt = self.env['connect.message'].sudo().search([
            ('message_sid', '=', self.provider['messages/rcs']['id'])])
        self.assertEqual(receipt.status, 'queued')
        self.assertEqual(receipt.telnyx_sms_profile_sid, self.profile.profile_sid)
        self.assertFalse(receipt._chat_delivery('message.finalized', {
            'messaging_profile_id': 'wrong', 'to': [{'status': 'delivered'}]}, 'delivered'))
        self.assertEqual(self.writes[1][1], 'messages/rcs')
        self.assertEqual(self.writes[1][2], {
            'type': 'RCS', 'messaging_profile_id': self.profile.profile_sid, 'agent_id': self.rcs.agent_id,
            'to': self.customer, 'agent_message': {'content_message': {'text': 'RCS only'}},
        })
        self.assertFalse(any(args.args[1] == self.window for args in self.request.call_args_list))

    def test_wrong_recipient_and_failed_status_never_append_to_history(self):
        for remote, event, channel in [
                ({'to': [{'phone_number': '+12025550099'}]}, self.wa_chat, 'whatsapp'),
                ({'to': [{'phone_number': self.customer, 'status': 'failed'}]}, self.rcs_chat, 'rcs')]:
            chat = self.take(event)
            self.provider['messages/' + channel].update(remote)
            result = self.profile.reply_assistant_chat(chat['id'], chat['revision'], 'Private operator text')
            self.assertEqual(result, {'status': 'unconfirmed'})
            self.assertEqual(self.profile.read_assistant_chat(chat['id'])['receipt'], 'check')
            with self.assertRaises(UserError):
                self.profile.reply_assistant_chat(chat['id'], chat['revision'], 'Second operator text')
        self.assertEqual([path for method, path, body in self.writes if method == 'POST'],
                         ['messages/whatsapp', 'messages/rcs'])

    def test_mismatched_sender_and_multi_recipient_are_not_acknowledged(self):
        chat = self.take()
        self.provider['messages/whatsapp'].update({'from': {'phone_number': '+12025550099'}})
        result = self.profile.reply_assistant_chat(chat['id'], chat['revision'], 'Private reply')
        self.assertEqual(result, {'status': 'unconfirmed'})
        chat = self.take(self.rcs_chat)
        self.provider['messages/rcs'].update({'to': [{'phone_number': self.customer}] * 2})
        result = self.profile.reply_assistant_chat(chat['id'], chat['revision'], 'Private reply')
        self.assertEqual(result, {'status': 'unconfirmed'})
        self.assertFalse(any(path.endswith('/message') for _, path, _ in self.writes))

    def test_successful_delivery_survives_history_error_envelope(self):
        chat = self.take()
        self.provider['messages/whatsapp'].update({
            'from': {'phone_number': self.wa.number}, 'to': [{'phone_number': self.customer, 'status': 'sent'}]})
        self.history_result = {'data': {'errors': [{'code': 'history-not-appended'}]}}
        result = self.profile.reply_assistant_chat(chat['id'], chat['revision'], 'Private reply')
        self.assertEqual(result, {'status': 'history_unconfirmed'})
        receipt = self.env['connect.message'].sudo().search([('message_sid', '=', 'whatsapp-receipt')])
        self.assertEqual(receipt.status, 'sent')
        self.assertFalse(receipt.telnyx_operator_history)
        self.assertNotIn('Private reply', receipt.body)
        with self.assertRaises(UserError):
            self.profile.reply_assistant_chat(chat['id'], chat['revision'], 'Another reply')

    def test_lost_receipt_or_history_never_resends(self):
        chat = self.take()
        self.provider['messages/whatsapp'] = {}
        self.assertEqual(self.profile.reply_assistant_chat(chat['id'], chat['revision'], 'Text'),
                         {'status': 'unconfirmed'})
        with self.assertRaises(UserError):
            self.profile.reply_assistant_chat(chat['id'], chat['revision'], 'Different text')
        self.assertEqual(len(self.writes), 2)
        self.assertEqual(self.profile.read_assistant_chat(chat['id'])['receipt'], 'check')
        chat = self.take(self.rcs_chat)
        self.fail_history = True
        self.assertEqual(self.profile.reply_assistant_chat(chat['id'], chat['revision'], 'Hello'),
                         {'status': 'history_unconfirmed'})
        with self.assertRaises(UserError):
            self.profile.reply_assistant_chat(chat['id'], chat['revision'], 'Hello')
        self.assertEqual(len(self.writes), 5)

    def test_staff_cannot_read_private_receipts_or_open_chats(self):
        user = self._create_connect_user('no_private_chat').user
        self._grant_group(user, 'connect.group_user')
        chat = self.take()
        self.profile.reply_assistant_chat(chat['id'], chat['revision'], 'Operator reply')
        receipt = self.env['connect.message'].sudo().search([('message_sid', '=', 'whatsapp-receipt')])
        self.assertTrue(receipt)
        with self.assertRaises(AccessError):
            receipt.with_user(user).read(['to_number'])
        staff = self.profile.with_user(user)
        count = self.request.call_count
        for method, args in ((staff.action_open_chats, ()), (staff.list_assistant_chats, ()),
                             (staff.read_assistant_chat, (chat['id'],)),
                             (staff.set_assistant_chat_mode, (chat['id'], chat['revision'], 'ai')),
                             (staff.reply_assistant_chat, (chat['id'], chat['revision'], 'Test'))):
            with self.assertRaises(AccessError):
                method(*args)
        self.assertEqual(self.request.call_count, count)

    def test_changed_version_requires_another_profile_review(self):
        self.provider['ai/assistants/assistant-test']['version_id'] = 'another-version'
        with self.assertRaisesRegex(UserError, 'Review'):
            self.profile.list_assistant_chats()
        self.assertFalse(self.writes)
        self.profile.action_review()
        self.assertEqual(len(self.profile.list_assistant_chats()), 2)

    def test_carrier_error_with_message_id_is_not_confirmed(self):
        chat = self.take()
        self.provider['messages/whatsapp']['errors'] = [{'title': 'Not accepted'}]
        self.assertEqual(self.profile.reply_assistant_chat(chat['id'], chat['revision'], 'Reply'),
                         {'status': 'unconfirmed'})
        self.assertEqual(len(self.writes), 2)

    def _chat_employee(self, login):
        user = self._create_connect_user(login).user
        self._grant_group(user, 'connect.group_user')
        return user

    def _assign(self, user, sid='conversation-a'):
        chat = self.profile.read_assistant_chat(sid)
        self.profile.assign_assistant_chat(sid, chat['revision'], user.id, chat['assignee_id'])
        return self.profile._chat_assignment(sid)

    def test_connect_admin_can_assign_to_supervisor_with_implied_user_access(self):
        admin = new_test_user(self.env, login='chat_admin', groups='base.group_user,connect.group_admin')
        supervisor = new_test_user(self.env, login='chat_supervisor', groups='base.group_user,connect.group_reporting')
        staff = self._chat_employee('chat_operator')
        outsider = new_test_user(self.env, login='chat_outsider', groups='base.group_user')
        self.assertFalse(admin.has_group('base.group_system'))
        profile = self.profile.with_user(admin)
        domain = profile.action_open_chats()['params']['operatorDomain']
        available = self.env['res.users'].with_user(admin).search(domain)
        self.assertIn(supervisor, available)
        self.assertIn(staff, available)
        self.assertNotIn(outsider, available)
        chat = profile.read_assistant_chat('conversation-a')
        profile.assign_assistant_chat(chat['id'], chat['revision'], supervisor.id, False)
        model = self.env['connect.telnyx.ai.chat'].with_user(supervisor)
        self.assertEqual([row['channel'] for row in model.list_assistant_chats()], ['WhatsApp'])
        self.assertFalse(model.with_user(staff).list_assistant_chats())

    def test_assigned_chat_beyond_the_first_page_stays_in_my_chats(self):
        alice = self._chat_employee('alice_busy_sender')
        self._assign(alice)
        newer = [dict(deepcopy(self.wa_chat), id='newer-%s' % i) for i in range(50)]

        def paged(method, path, **kwargs):
            if path != 'ai/conversations':
                return self.carrier(method, path, **kwargs)
            page = kwargs['params'].get('page[number]', 1)
            return {'data': deepcopy(newer if page == 1 else [self.wa_chat])}

        self.request.side_effect = paged
        chats = self.env['connect.telnyx.ai.chat'].with_user(alice).list_assistant_chats()
        self.assertEqual([chat['customer'] for chat in chats], [self.customer])
        self.assertNotIn('conversation-a', {chat['id'] for chat in self.profile.list_assistant_chats()})

    def test_staff_only_sees_assigned_chats_and_cannot_change_grants(self):
        alice = self._chat_employee('alice_my_chats')
        bob = self._chat_employee('bob_my_chats')
        wa = self._assign(alice)
        rcs = self._assign(bob, 'conversation-b')
        model = self.env['connect.telnyx.ai.chat'].with_user(alice)
        self.assertEqual(model.search([]), wa)
        self.assertEqual(model.list_assistant_chats()[0]['id'], wa.id)
        self.assertEqual([row['channel'] for row in model.list_assistant_chats()], ['WhatsApp'])
        self.assertEqual([row['id'] for row in model.with_user(bob).list_assistant_chats()], [rcs.id])
        self.assertEqual(wa.with_user(alice).read(['user_id'])[0]['user_id'][0], alice.id)
        for field in ('profile_id', 'conversation_sid', 'route_token'):
            self.assertNotIn(field, model.fields_get())
            with self.assertRaises(AccessError):
                wa.with_user(alice).read([field])
        count = self.request.call_count
        with self.assertRaises(AccessError):
            wa.with_user(alice).write({'user_id': bob.id})
        with self.assertRaises(AccessError):
            wa.with_user(alice).unlink()
        with self.assertRaises(AccessError):
            model.create({'profile_id': self.profile.id, 'user_id': alice.id, 'conversation_sid': 'conversation-a'})
        with self.assertRaises(AccessError):
            self.profile.with_user(alice).assign_assistant_chat('conversation-a', 'fake', alice.id, False)
        with self.assertRaises(AccessError):
            self.profile.with_user(alice).action_disconnect()
        other = rcs.with_user(alice)
        for method, args in ((other.read, (['user_id'],)), (other.read_assistant_chat, ()),
                             (other.set_assistant_chat_mode, ('foreign', 'mine')),
                             (other.set_assistant_chat_mode, ('foreign', 'ai')),
                             (other.reply_assistant_chat, ('foreign', 'No'))):
            with self.assertRaises(AccessError):
                method(*args)
        self.assertEqual(self.request.call_count, count)
        self.assertFalse(self.writes)

    def test_employee_takes_replies_and_returns_only_the_whatsapp_chat(self):
        employee = self._chat_employee('take_whatsapp')
        assignment = self._assign(employee).with_user(employee)
        self.assertFalse(self.writes)
        chat = assignment.read_assistant_chat()
        self.assertEqual((chat['id'], chat['mode']), (assignment.id, 'ai'))
        self.assertNotIn('assignee_id', chat)
        self.assertEqual([msg['text'] for msg in chat['messages']], ['Welcome', 'Can I book?'])
        with self.assertRaises(UserError):
            assignment.reply_assistant_chat(chat['revision'], 'Before takeover')
        taken = assignment.set_assistant_chat_mode(chat['revision'], 'mine')
        self.assertEqual((taken['id'], taken['mode']), (assignment.id, 'mine'))
        self.assertEqual(assignment.read_assistant_chat()['mode'], 'mine')
        self.assertEqual(assignment.reply_assistant_chat(taken['revision'], 'Welcome back!'), {'status': 'sent'})
        receipt = self.env['connect.message'].sudo().search([('message_sid', '=', 'whatsapp-receipt')])
        self.assertEqual(receipt.sender_user, employee)
        self.assertNotIn('Welcome back!', receipt.body)
        self.assertEqual(assignment.read_assistant_chat()['receipt'], 'sent')
        with self.assertRaises(AccessError):
            receipt.with_user(employee).read(['body'])
        back = assignment.set_assistant_chat_mode(taken['revision'], 'ai')
        self.assertEqual(back['mode'], 'ai')
        self.assertFalse(self.rcs_chat['metadata'].get('ai_disabled'))
        self.assertEqual([op[1] for op in self.writes],
                         [self.path, 'messages/whatsapp', self.path + '/message', self.path])

    def test_lost_reply_blocks_resend_after_admin_takeover(self):
        employee = self._chat_employee('handover_receipt')
        assignment = self._assign(employee).with_user(employee)
        chat = assignment.read_assistant_chat()
        taken = assignment.set_assistant_chat_mode(chat['revision'], 'mine')
        self.provider['messages/whatsapp'] = {}
        self.assertEqual(assignment.reply_assistant_chat(taken['revision'], 'Hello'),
                         {'status': 'unconfirmed'})
        assignment.set_assistant_chat_mode(taken['revision'], 'ai')
        admin = self.take()
        self.assertEqual(self.profile.read_assistant_chat(admin['id'])['receipt'], 'check')
        with self.assertRaises(UserError):
            self.profile.reply_assistant_chat(admin['id'], admin['revision'], 'Hello')
        self.assertEqual(sum(path == 'messages/whatsapp' for _, path, _ in self.writes), 1)

    def test_employee_rcs_reply_uses_the_bound_agent_without_profile_access(self):
        employee = self._chat_employee('take_rcs')
        assignment = self._assign(employee, 'conversation-b').with_user(employee)
        row = assignment.read_assistant_chat()
        self.assertEqual((row['channel'], row['id']), ('RCS', assignment.id))
        taken = assignment.set_assistant_chat_mode(row['revision'], 'mine')
        self.assertEqual(assignment.reply_assistant_chat(taken['revision'], 'Hello'), {'status': 'sent'})
        self.assertEqual(self.writes[1][1], 'messages/rcs')
        self.assertEqual(self.writes[1][2]['agent_id'], self.rcs.agent_id)
        self.assertNotIn('sms_fallback', self.writes[1][2])
        self.assertEqual(assignment.set_assistant_chat_mode(taken['revision'], 'ai')['mode'], 'ai')

    def test_operator_history_advances_the_turn_before_return_to_ai(self):
        employee = self._chat_employee('operator_history')
        for chat in (self.wa_chat, self.rcs_chat):
            with self.subTest(chat=chat['id']):
                assignment = self._assign(employee, chat['id']).with_user(employee)
                current = assignment.read_assistant_chat()
                taken = assignment.set_assistant_chat_mode(current['revision'], 'mine')
                self.assertEqual(assignment.reply_assistant_chat(taken['revision'], 'Booked.'), {'status': 'sent'})
                path = 'ai/conversations/' + chat['id']
                history = self.writes[-1]
                self.assertEqual(history[:2], ('POST', path + '/message'))
                turn = history[2]
                self.assertEqual(turn['metadata']['odoo_reply'], 'true')
                self.assertEqual(turn['role'], 'assistant')
                at = (self.now + timedelta(seconds=1)).isoformat()
                chat['last_message_at'] = at
                self.provider[path + '/messages'].append(dict(turn, text=turn['content'], sent_at=at))
                before = len(self.writes)
                with self.assertRaises(UserError):
                    assignment.reply_assistant_chat(taken['revision'], 'Booked.')
                self.assertEqual(len(self.writes), before)
                updated = assignment.read_assistant_chat()
                self.assertEqual(updated['messages'][-1], {'text': 'Booked.', 'role': 'operator', 'at': at})
                self.assertEqual(assignment.set_assistant_chat_mode(updated['revision'], 'ai')['mode'], 'ai')

    def test_reassignment_and_revocation_invalidate_old_access(self):
        alice = self._chat_employee('alice_reassign')
        bob = self._chat_employee('bob_reassign')
        original = self._assign(alice)
        first = original.with_user(alice)
        old = first.read_assistant_chat()
        self.assertEqual(self._assign(bob), original)
        with self.assertRaises(AccessError):
            first.read_assistant_chat()
        with self.assertRaises(AccessError):
            first.set_assistant_chat_mode(old['revision'], 'mine')
        with self.assertRaisesRegex(UserError, 'assignment changed'):
            self.profile.assign_assistant_chat('conversation-a', old['revision'], False, alice.id)
        second = original.with_user(bob)
        chat = second.read_assistant_chat()
        taken = second.set_assistant_chat_mode(chat['revision'], 'mine')
        admin = self.profile.read_assistant_chat('conversation-a')
        self.assertEqual((admin['mode'], admin['assignee_id']), ('delegated', bob.id))
        with self.assertRaisesRegex(UserError, 'Return this chat'):
            self._assign(alice)
        self.profile.assign_assistant_chat('conversation-a', admin['revision'], False, bob.id)
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(self.wa_chat['metadata']['ai_disabled'], 'true')
        self.assertFalse(original.exists())
        self.assertEqual(second.list_assistant_chats(), [])
        with self.assertRaises(AccessError):
            second.reply_assistant_chat(taken['revision'], 'No')
        with self.assertRaises(AccessError):
            second.set_assistant_chat_mode(taken['revision'], 'ai')
        result = self.profile.set_assistant_chat_mode('conversation-a', admin['revision'], 'ai')
        self.assertEqual(result['mode'], 'ai')
        self.assertEqual(len(self.writes), 2)

    def test_later_chat_same_address_and_changed_route_do_not_inherit_grant(self):
        employee = self._chat_employee('route_guard')
        assignment = self._assign(employee).with_user(employee)
        old = assignment.read_assistant_chat()
        self.provider['ai/conversations'].append(dict(deepcopy(self.wa_chat), id='new-thread'))
        self.wa_chat['metadata']['telnyx_end_user_target'] = '+12025550044'
        self.assertFalse(assignment.list_assistant_chats())
        count = sum(c.args[1].endswith('/messages') for c in self.request.call_args_list)
        with self.assertRaises(AccessError):
            assignment.read_assistant_chat()
        with self.assertRaises(UserError):
            assignment.set_assistant_chat_mode(old['revision'], 'mine')
        self.assertEqual(sum(c.args[1].endswith('/messages') for c in self.request.call_args_list), count)
        self.assertFalse(self.writes)

    def test_company_boundary_and_ineligible_operator(self):
        office = self.env['res.company'].create({'name': 'Out of scope for assistant chats'})
        employee = self._chat_employee('company_chat')
        employee.sudo().write({'company_ids': [(4, office.id)]})
        assignment = self._assign(employee)
        other = assignment.with_user(employee).with_context(allowed_company_ids=[office.id])
        count = self.request.call_count
        with self.assertRaises(AccessError):
            other.read_assistant_chat()
        self.assertFalse(other.list_assistant_chats())
        self.assertEqual(count, self.request.call_count)
        outsider = self._chat_employee('wrong_company_chat')
        outsider.sudo().write({'company_id': office.id, 'company_ids': [(6, 0, [office.id])]})
        with self.assertRaisesRegex(UserError, 'active Connect user'), self.env.cr.savepoint():
            self._assign(outsider)
        self.assertEqual(assignment.user_id, employee)
        self.assertFalse(self.writes)

    def test_pending_review_does_not_strand_another_profiles_paused_chat(self):
        employee = self._chat_employee('operator_two_profiles')
        assigned = self._assign(employee).with_user(employee)
        info = assigned.read_assistant_chat()
        assigned.set_assistant_chat_mode(info['revision'], 'mine')

        agent = self.Assistant.create({'name': 'Second agent', 'sid': 'second-agent'})
        sender = self.env['connect.telnyx.rcs_agent'].create({
            'agent_id': 'second-rcs', 'agent_name': 'Second chat', 'profile_id': 'second-profile',
            'enabled': True})
        profile = self.env['connect.telnyx.ai.messaging'].create({
            'name': 'Second profile', 'assistant_id': agent.id,
            'profile_sid': 'second-profile', 'rcs_id': sender.id})
        remote = self.provider['ai/assistants/second-agent'] = {
            'id': agent.sid, 'version_id': 'v1', 'enabled_features': ['telephony'],
            'privacy_settings': {'data_retention': True}}
        self.provider['messaging_profiles/second-profile'] = {'id': profile.profile_sid, 'enabled': True}
        self.provider['messaging_profiles/second-profile/phone_numbers'] = []
        self.provider['messaging/rcs/agents'].append({
            'agent_id': sender.agent_id, 'profile_id': profile.profile_sid, 'enabled': True})
        profile.action_review()
        profile.action_prepare()
        profile.action_connect()
        chat = self.chat('conversation-c', 'rcs_chat', sender.agent_id)
        chat['metadata'].update(assistant_id=agent.sid, messaging_profile_id=profile.profile_sid)
        self.provider['ai/conversations'].append(chat)
        self.provider['ai/conversations/conversation-c'] = chat
        self.provider['ai/conversations/conversation-c/messages'] = [{'role': 'user', 'text': 'Help'}]
        info = profile.read_assistant_chat(chat['id'])
        profile.assign_assistant_chat(chat['id'], info['revision'], employee.id, False)
        self.assertEqual(len(assigned.list_assistant_chats()), 2)

        remote['version_id'] = 'v3'
        rows = assigned.list_assistant_chats()
        self.assertEqual([(row['id'], row['mode']) for row in rows], [(assigned.id, 'mine')])
        self.assertEqual(assigned.set_assistant_chat_mode(rows[0]['revision'], 'ai')['mode'], 'ai')
        self.provider['ai/assistants/assistant-test']['version_id'] = 'v3'
        with self.assertRaisesRegex(UserError, 'could not be verified'):
            assigned.list_assistant_chats()

    def test_archived_assistant_skipped_without_breaking_my_chats(self):
        employee = self._chat_employee('archived_chat')
        assignment = self._assign(employee).with_user(employee)
        chat = assignment.read_assistant_chat()
        assignment.set_assistant_chat_mode(chat['revision'], 'mine')
        self.settings.set_param('telnyx_auto_sync', True)
        assistant = self.assistant.with_context(skip_telnyx_ai_sync=False)
        count = self.request.call_count
        assistant.action_archive()
        self.assertEqual(assignment.list_assistant_chats(), [])
        assistant.action_unarchive()
        self.assertEqual(self.request.call_count, count)
        restored = assignment.list_assistant_chats()
        self.assertEqual([(row['id'], row['mode']) for row in restored], [(assignment.id, 'mine')])
        self.assertEqual(assignment.set_assistant_chat_mode(restored[0]['revision'], 'ai')['mode'], 'ai')

    def test_disconnect_clears_grants_without_touching_chat_history(self):
        staff = self._chat_employee('disconnect_chat')
        assignment = self._assign(staff)
        self.profile.action_disconnect()
        self.assertFalse(assignment.exists())
        self.assertFalse(self.env['connect.telnyx.ai.chat'].with_user(staff).list_assistant_chats())
        self.assertEqual([(m, path) for m, path, body in self.writes],
                         [('PATCH', 'messaging_profiles/assistant-profile')])

    def test_assignment_events_are_private_and_content_free(self):
        alice = self._chat_employee('alice_grant_notice')
        bob = self._chat_employee('bob_grant_notice')
        with patch.object(type(self.env['bus.bus']), '_sendone') as send:
            assigned = self._assign(alice)
            self._assign(bob)
            assigned.unlink()
        changes = [c.args for c in send.call_args_list if c.args[1] == 'connect_telnyx.chat_assignment']
        self.assertEqual([(partner, event) for partner, kind, event in changes], [
            (alice.partner_id, {'id': assigned.id, 'removed': False}),
            (alice.partner_id, {'id': assigned.id, 'removed': True}),
            (bob.partner_id, {'id': assigned.id, 'removed': False}),
            (bob.partner_id, {'id': assigned.id, 'removed': True}),
        ])
