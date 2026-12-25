import json
from datetime import datetime, timedelta, timezone
from xml.etree import ElementTree

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tests import tagged

from ..models.ai_briefing import speaker_lines
from ..models.queue_agent import SIGNED_DOMAIN
from .test_ai_assistant import TelnyxAssistantCommon


@tagged('post_install', '-at_install')
class TestTelnyxBriefing(TelnyxAssistantCommon):

    def setUp(self):
        super().setUp()
        self.employee = self._create_web_phone_user('brief_user')
        self.other = self._create_web_phone_user('brief_other')
        for user in (self.employee, self.other):
            self._grant_group(user.user, 'connect.group_user')
        self.settings = self.env['connect.settings'].sudo()
        self.settings.set_param('telnyx_verify_requests', True)
        self.settings.set_param('telnyx_private_analysis', False)
        self.assistant.write({
            'manager': self.employee.id, 'transfer_enabled': True,
            'check_registration_before_transfer': False, 'live_briefing': True,
            'record_calls': True,
        })
        self.call = self.env['connect.call'].create({
            'caller': '+12025550180', 'status': 'in-progress', 'direction': 'incoming',
            'telnyx_ai_assistant': self.assistant.id, 'routing_company_id': self.env.company.id,
            'telnyx_ai_conversation_id': 'brief-chat', 'telnyx_call_sid': 'brief-sid',
        })
        self.env['connect.channel'].create({'sid': 'brief-sid', 'call': self.call.id})
        self.signed = self.call.with_user(self.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)
        self.session = 'briefing-session'
        self.now = datetime.now(timezone.utc)

    def offer(self):
        targets, _missing = self.assistant._transfer_targets(self.call)
        self.signed._offer_telnyx_briefing(targets, 'brief-sid')
        self.assertIn('?X-Odoo-Brief=', targets[0]['to'])
        return targets[0]['to'].split('=')[-1]

    def history(self, text='Need repair', **changes):
        return self.signed._on_telnyx_history(self.assistant.id, dict({
            'CallSid': 'brief-sid', 'CallSessionId': self.session,
            'CallStatus': 'message_history_updated', 'Timestamp': self.now.isoformat(),
            'MessageHistory': json.dumps([
                {'role': 'system', 'content': 'private instructions'},
                {'role': 'user', 'content': text},
                {'role': 'assistant', 'tool_calls': [{}], 'content': 'private'},
                {'role': 'tool', 'content': 'order details'},
                {'role': 'assistant', 'content': [{'type': 'text', 'text': 'Which bike?'}]},
            ]),
        }, **changes))

    def read(self, ref, employee=None, session=None):
        return self.env['connect.call'].with_user((employee or self.employee).user).telnyx_read_briefing(
            ref, session or self.session)

    def test_scoped_conversation_and_replays(self):
        ref = self.offer()
        self.assertTrue(self.history())
        self.assertFalse(self.history('duplicate'))
        self.assertFalse(self.history('old', Timestamp=(self.now - timedelta(seconds=1)).isoformat()))
        self.assertEqual(self.offer(), ref)
        self.assertEqual(self.read(ref), [
            {'role': 'user', 'text': 'Need repair'}, {'role': 'assistant', 'text': 'Which bike?'}])
        self.assertNotIn('private', str(self.call.telnyx_briefing_data))
        self.assertFalse(self.read(ref, self.other))
        self.assertFalse(self.read(ref, session='wrong-session'))
        self.assertFalse(self.read('B' * 32))
        self.assertFalse(self.read(False))
        with self.assertRaises(AccessError):
            self.call.with_user(self.employee.user).read(['telnyx_briefing_data'])
        self.assistant.manager = self.other
        self.assertFalse(self.read(ref))

    def test_employee_in_two_departments_can_read_either_offer(self):
        groups = self.env['connect.telnyx.callflow'].create([
            {'name': name, 'ring_users': [(6, 0, self.employee.ids)]}
            for name in ('Sales', 'Support')])
        self.assistant.write({'receptionist_mode': 'company', 'transfer_callflows': [(6, 0, groups.ids)]})
        targets, _missing = self.assistant._transfer_targets(self.call)
        self.assertCountEqual([row['name'] for row in targets], ['Sales', 'Support'])
        self.signed._offer_telnyx_briefing(targets, 'brief-sid')
        self.assertTrue(self.history())
        for row in targets:
            ref = row['to'].split('?X-Odoo-Brief=')[-1]
            self.assertTrue(self.read(ref))
            self.assertFalse(self.read(ref, self.other))

    def test_event_binding_and_terminal_cleanup(self):
        self.assertFalse(self.history())
        ref = self.offer()
        for change in ({'CallSid': 'other'}, {'ConversationId': 'other'}, {'CallSessionId': ''},
                       {'Timestamp': 'bad'}, {'Timestamp': '2020-01-02T18:00:00Z'},
                       {'CallStatus': 'conversation_messages_added'}, {'MessageHistory': 'not JSON'}):
            self.assertFalse(self.history(**change))
        self.assertFalse(self.call._on_telnyx_history(self.assistant.id, {}))
        self.assertTrue(self.history())
        self.assertFalse(self.history(CallSessionId='other-session',
                                      Timestamp=(self.now + timedelta(seconds=1)).isoformat()))
        self.call.status = 'completed'
        self.assertFalse(self.call.telnyx_briefing_data)
        self.assertFalse(self.call.telnyx_briefing_session)
        self.assertFalse(self.read(ref))
        self.assertFalse(self.history())

    def test_failed_dial_keeps_briefing_until_caller_hangs_up(self):
        root = self.call.channels
        root.write({'status': 'in-progress', 'technical_direction': 'inbound'})
        ref = self.offer()
        self.assertTrue(self.history())
        self.call._on_telnyx_call_status({
            'CallSid': 'brief-failed', 'ParentCallSid': root.sid, 'Direction': 'outbound-dial',
            'CallStatus': 'failed', 'From': self.call.caller, 'To': 'sip:employee@example.test'})
        self.assertTrue(self.read(ref))
        self.call._on_telnyx_call_status({'CallSid': root.sid, 'CallStatus': 'completed'})
        self.assertFalse(self.call.telnyx_briefing_data)
        self.assertFalse(self.read(ref))

    def test_privacy_and_verification_gates(self):
        xml = ElementTree.fromstring(self.assistant._render({'CallSid': 'brief-sid'}))
        attrs = xml.find('Connect/AIAssistant').attrib
        self.assertTrue(attrs['conversationMessagesCallback'].endswith(
            '/telnyx/webhook/assistant/%s/history' % self.assistant.id))
        self.assertEqual(attrs['conversationMessagesCallbackMethod'], 'POST')
        def enabled():
            return self.assistant._remote_payload()['telephony_settings']['send_message_history_updates']
        self.assertTrue(enabled())
        ref = self.offer()
        self.assertTrue(self.history())
        self.settings.set_param('telnyx_private_analysis', True)
        self.assertFalse(enabled())
        self.assertFalse(self.read(ref))
        self.settings.set_param('telnyx_private_analysis', False)
        self.settings.set_param('telnyx_verify_requests', False)
        self.assertFalse(self.read(ref))
        self.settings.set_param('telnyx_verify_requests', True)
        self.assistant.record_calls = False
        self.assertFalse(enabled())
        self.assertFalse(self.read(ref))
        self.assistant.live_briefing = False
        self.assertNotIn('conversationMessagesCallback', self.assistant._render({'CallSid': 'brief-sid'}))

    def test_expired_data_is_not_served_even_before_cron(self):
        ref = self.offer()
        self.assertTrue(self.history())
        self.call.telnyx_briefing_expiry = fields.Datetime.now() - timedelta(seconds=1)
        self.assertFalse(self.read(ref))
        self.call._expire_telnyx_briefings()
        self.assertFalse(self.call.telnyx_briefing_data)
        self.assertFalse(self.call.telnyx_briefing_expiry)

    def test_bounded_text_only(self):
        result = speaker_lines(json.dumps([{'role': 'user', 'content': str(n) + 'x' * 400}
                                           for n in range(10)]))
        self.assertEqual(len(result), 6)
        self.assertEqual(result[0]['text'][0], '4')
        self.assertEqual(len(result[0]['text']), 320)
        self.assertIsNone(speaker_lines('a' * 65537))
        self.assertIsNone(speaker_lines('{}'))
        self.assertFalse(speaker_lines('[null, {"role":"tool","content":"private"}]'))
