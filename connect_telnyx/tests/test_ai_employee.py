from copy import deepcopy
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from ..models.ai_employee import stamp
from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestEmployeeAssistant(TelnyxTestCommon):
    def setUp(self):
        super().setUp()
        self.phone = '+12025550144'
        self.agent = self._create_connect_user('employee-voice', telnyx_employee_phone=self.phone)
        self._grant_group(self.agent.user, 'connect.group_user')
        self.profile = '4945ff81-d9f1-44ed-a20d-ecaf7e743a3a'
        settings = self.env['connect.settings'].sudo()
        settings.set_param('telnyx_verify_requests', True)
        self.assistant = self.env['connect.telnyx.ai_assistant'].sudo().create({
            'name': 'Staff', 'sid': 'staff', 'receptionist_mode': 'employee', 'transfer_enabled': False,
            'employee_company_id': self.env.company.id, 'employee_profile': self.profile,
            'employee_ids': [(4, self.agent.id)]})
        self.call = self.env['connect.call'].create({
            'caller': self.phone, 'called': '+12025550145', 'direction': 'incoming',
            'status': 'in-progress', 'routing_company_id': self.env.company.id,
            'telnyx_ai_assistant': self.assistant.id, 'telnyx_logged': True})
        self.leg = self.env['connect.channel'].sudo().create({
            'sid': 'v3:employee', 'call': self.call.id, 'technical_direction': 'inbound',
            'caller': self.phone, 'called': self.call.called,
            'status': 'in-progress', 'telnyx_capture_verified': True})
        self.provider = self.startPatcher(patch.object(type(settings), '_telnyx_api_request', side_effect=self.api))

    def api(self, method, path, payload=None, **kw):
        if method == 'GET':
            return {'data': {'id': self.profile, 'daily_spend_limit_enabled': True, 'daily_spend_limit': 2,
                             'sms': {'code_length': 6, 'whitelisted_destinations': ['US']}}}
        if path == 'verifications/sms':
            self.assertEqual(payload['phone_number'], self.phone)
            return {'data': dict(payload, id=self.profile, status='pending', type='sms')}
        self.assertEqual(path, 'verifications/%s/actions/verify' % self.profile)
        return {'data': {'response_code': 'accepted' if payload['code'] == '019358' else 'rejected',
                         'phone_number': self.phone}}

    def tool(self, name, **values):
        return self.assistant._employee_dispatch(name, values, self.leg.sid)

    def test_webhook_greeting_keeps_login_setting_private(self):
        assistant = self.assistant.with_user(self.env.ref('connect.user_connect_webhook'))
        self.assertIn('SMS', assistant._employee_variables()['odoo_initial_greeting'])
        with self.assertRaises(AccessError):
            assistant.read(['employee_login'])

    def test_archived_assistant_never_exports_the_conversation(self):
        call = self.env['connect.call'].create({
            'caller': self.phone, 'called': '+12025550145', 'direction': 'incoming', 'status': 'completed'})
        self.env['connect.channel'].sudo().create({
            'sid': 'v3:employee-archived', 'call': call.id, 'status': 'completed'})
        self.assistant.active = False
        for metadata in ({'assistant_id': self.assistant.sid}, {}):
            if not metadata:
                call.telnyx_ai_assistant = self.assistant
            self.assertFalse(call._telnyx_sync_ai_conversation({
                'id': 'employee-chat', 'metadata': dict(metadata, call_control_id='v3:employee-archived')}))
        self.provider.assert_not_called()
        self.assertFalse(call.recording_ids)

    def test_switching_to_employee_mode_clears_hidden_customer_options(self):
        draft = self.env['connect.telnyx.ai_assistant'].sudo().new({
            'name': 'Staff', 'receptionist_mode': 'employee', 'structured_intake': True})
        draft._onchange_employee_mode()
        self.assertFalse(draft.structured_intake)
        self.assertFalse(draft.specialist_ids)

    def test_messaging_draft_cannot_disable_employee_login(self):
        sender = self.env['connect.telnyx.whatsapp_sender'].create({
            'number': '+12025550146', 'phone_number_id': 'wa46', 'waba_id': 'business46'})
        profiles = self.env['connect.telnyx.ai.messaging'].sudo()
        values = {'name': 'Customer service', 'profile_sid': 'customer-profile', 'whatsapp_id': sender.id}
        with self.assertRaises(UserError):
            profiles.create(dict(values, assistant_id=self.assistant.id))
        customer = self.env['connect.telnyx.ai_assistant'].sudo().with_context(skip_telnyx_ai_sync=True).create({
            'name': 'Customer service', 'instructions': 'Help customers.', 'sid': 'customer-assistant'})
        draft = profiles.create(dict(values, assistant_id=customer.id))
        with self.assertRaises(UserError):
            draft.assistant_id = self.assistant
        self.assertEqual(draft.assistant_id, customer)
        self.assertFalse(self.assistant._messaging_profile())
        self.assertTrue(self.tool('request_employee_verification')['ok'])
        self.assertTrue(self.tool('verify_employee_code', code='019358')['ok'])

    def test_only_employee_tools_and_single_sign_in(self):
        remote = self.assistant._remote_payload()
        self.assertEqual({t['webhook']['name'] for t in remote['tools'] if t['type'] == 'webhook'},
                         {'get_employee_session', 'request_employee_verification', 'verify_employee_code'})
        self.assertFalse(self.tool('request_employee_verification', phone=self.phone)['ok'])
        self.assertTrue(self.tool('request_employee_verification')['ok'])
        self.assertTrue(self.tool('verify_employee_code', code='019358')['ok'])
        self.assertFalse(self.tool('verify_employee_code', code='019358')['ok'])
        self.assertFalse(self.tool('lookup_contact')['ok'])
        self.assertTrue(self.tool('get_employee_session')['authenticated'])
        self.assertNotIn('019358', self.call.telnyx_employee_audit)
        self.assistant.employee_ids = False
        self.assertFalse(self.tool('get_employee_session')['ok'])

    def test_employee_publication_detaches_the_previous_insight_group(self):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('telnyx_ai_summary_insight_id', 'insight-test')
        settings.set_param('telnyx_ai_summary_group_id', 'group-test')
        self.env['connect.telnyx.number'].get_number_app().with_context(skip_telnyx_sync=True).sid = 'number-app'
        assistant = self.assistant.with_context(skip_telnyx_ai_sync=True)
        self.provider.side_effect = None
        self.provider.return_value = {'data': {'id': assistant.sid}}
        assistant.receptionist_mode = 'company'
        assistant.action_push_to_telnyx()
        self.assertEqual(self.provider.call_args.kwargs['payload']['insight_settings'],
                         {'insight_group_id': 'group-test'})
        assistant.receptionist_mode = 'employee'
        assistant.action_push_to_telnyx()
        self.assertEqual(self.provider.call_args.kwargs['payload']['insight_settings'],
                         {'insight_group_id': None})

    def test_employee_tools_serialize_before_dispatch(self):
        names = {'get_employee_session', 'request_employee_verification', 'verify_employee_code'}
        self.assertLessEqual(names, self.assistant._local_voice_writes())
        self.assertTrue(self.assistant._prepare_voice_tool(self.call, 'get_employee_session', {}))
        customer = self.env['connect.telnyx.ai_assistant'].sudo().with_context(skip_telnyx_ai_sync=True).create({
            'name': 'Customer service', 'instructions': 'Help customers.', 'sid': 'customer-assistant'})
        self.assertFalse(names & customer._local_voice_writes())

    def test_action_code_follows_login_after_an_earlier_call(self):
        earlier = self.env['connect.call'].create({
            'caller': self.phone, 'called': self.call.called, 'direction': 'incoming', 'status': 'completed'})
        earlier.sudo()._store_voice_state(telnyx_employee_session={
            'closed': True, 'sms': [stamp(-1200)]})
        self.assertTrue(self.tool('request_employee_verification')['ok'])
        self.assertTrue(self.tool('verify_employee_code', code='019358')['ok'])
        call = self.call.sudo()
        data = deepcopy(call.telnyx_employee_session)
        # This call's login is the newest SMS, so its first action code needs no pause.
        self.assertEqual(call._employee_sms(self.agent, self.assistant, data, 'action')['status'], 'code_sent')
        call._store_voice_state(telnyx_employee_session=data)
        # A second action code is spaced, and the hourly allowance of three is spent.
        self.assertEqual(call._employee_sms(self.agent, self.assistant, data, 'action')['error'], 'sms_limit')
        self.assertEqual(len(data['sms']), 2)

    def test_lockout_and_unverified_channel(self):
        self.leg.telnyx_capture_verified = False
        self.assertFalse(self.tool('request_employee_verification')['ok'])
        self.provider.assert_not_called()
        self.leg.telnyx_capture_verified = True
        self.assertTrue(self.tool('request_employee_verification')['ok'])
        for code in ('111111', '111112', '111113', '019358'):
            self.assertFalse(self.tool('verify_employee_code', code=code)['ok'])
        self.assertEqual(self.provider.call_count, 5)
        with self.assertRaises(AccessError):
            self.call.write({'telnyx_employee_session': {'expires': 'Z'}})

    def test_expiry_and_call_end(self):
        self.tool('request_employee_verification')
        state = self.call.sudo().telnyx_employee_session
        state['challenge']['until'] = '2000-01-01 00:00:00'
        self.call.sudo()._store_voice_state(telnyx_employee_session=state)
        self.assertFalse(self.tool('verify_employee_code', code='019358')['ok'])
        self.assertFalse(self.tool('request_employee_verification')['ok'])
        self.call.status = 'completed'
        self.assertFalse(self.tool('get_employee_session')['ok'])
        self.assertNotIn('challenge', self.call.sudo().telnyx_employee_session)

    def test_employee_mode_clears_both_keypad_options(self):
        draft = self.env['connect.telnyx.ai_assistant'].new({
            'name': 'Draft', 'receptionist_mode': 'employee', 'transfer_enabled': True,
            'require_transfer_acceptance': True, 'keypad_acceptance': True, 'keypad_voice_reply': True})
        draft._onchange_employee_mode()
        self.assertFalse(draft.keypad_acceptance)
        self.assertFalse(draft.keypad_voice_reply)
