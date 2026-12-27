"""Instruction fetch and late-request shapes observed on the Odoo 19 test DIDs."""
from copy import deepcopy
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged

from .common import TelnyxTestCommon


LEG = '00000000-0000-4000-8000-000000000057'


@tagged('post_install', '-at_install')
class TestTelnyxDelivery(TelnyxTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.admin = new_test_user(cls.env, login='delivery_admin', groups='base.group_user,connect.group_admin')
        cls.employee = new_test_user(cls.env, login='delivery_user', groups='base.group_user,connect.group_user')
        cls.call = cls.env['connect.call'].create({
            'caller': '+12025550180', 'called': '+12025550181', 'telnyx_call_sid': 'v3:late-root',
            'direction': 'outgoing', 'status': 'completed', 'duration': 4, 'telnyx_route_reason': 'unreachable'})
        cls.root = cls.env['connect.channel'].create({
            'sid': cls.call.telnyx_call_sid, 'call': cls.call.id, 'status': 'completed', 'duration': 4,
            'caller': cls.call.caller, 'called': cls.call.called})

    def setUp(self):
        super().setUp()
        self.requests = []
        self.transport = {'record_type': 'sip-trunking', 'is_callcontrol': True, 'direction': 'inbound',
                          'fs_channel_id': 'transport', 'call_control_id': self.root.sid,
                          'telnyx_session_id': 'one'}
        self.control = {'record_type': 'call-control', 'direction': 'inbound', 'telnyx_session_id': 'one',
                        'fs_channel_id': 'transport', 'telnyx_leg_id': LEG}
        self.events = [
            self.instruction('failed', True),
            {'id': 'problem', 'leg_id': LEG, 'name': 'texml.error', 'payload': {
                'code': 75000, 'details': 'private response text'}},
            {'id': 'end', 'leg_id': LEG, 'name': 'session.stopped'}]
        self.pages = 1
        self.error_page = None
        mock = patch.object(type(self.env['connect.settings']), '_telnyx_api_request', side_effect=self.carrier)
        mock.start()
        self.addCleanup(mock.stop)

    def instruction(self, key, failed):
        return {'id': key, 'name': 'instructions.fetch', 'leg_id': LEG, 'failed': failed,
                'webhook_delivery': {'status': 'failed' if failed else 'delivered',
                    'started_at': '2026-12-17T15:17:40.103634Z', 'finished_at': '2026-12-17T15:17:55.186600Z'},
                'payload': {'request': {'body': {
                    'CallSid': self.root.sid, 'Direction': 'inbound', 'From': self.call.caller, 'To': self.call.called}},
                    'response': {} if failed else {'status': 200, 'body': 'private response text'}}}

    def carrier(self, method, path, params, timeout):
        self.assertEqual(method, 'GET')
        self.requests.append(path)
        if path == 'detail_records':
            row = self.transport if params['filter[record_type]'] == 'sip-trunking' else self.control
            return {'data': [row], 'meta': {'total_pages': 1, 'total_results': 1}}
        self.assertEqual(path, 'call_events')
        self.assertEqual(params['filter[leg_id]'], LEG)
        page = params['page[number]']
        result = {'data': self.events[page - 1::self.pages], 'meta': {
            'total_pages': self.pages, 'total_results': len(self.events), 'page_number': page}}
        if page == self.error_page:
            result['errors'] = [{'code': 'incomplete'}]
        return result

    def check(self):
        return self.call.with_user(self.admin).action_check_telnyx_delivery()

    def test_completed_prompt_is_not_proof_of_delivery(self):
        with patch.object(type(self.call), 'register_call') as register, \
                patch.object(type(self.call), '_match_call_records') as match:
            self.check()
            self.check()
            register.assert_not_called()
            match.assert_not_called()
        self.assertEqual(self.call.telnyx_delivery_state, 'failed')
        self.assertEqual(self.call.telnyx_delivery_code, '75000')
        self.assertAlmostEqual(self.call.telnyx_delivery_seconds, 15.083, places=3)
        self.assertEqual(self.call.telnyx_delivery_count, 1)
        self.assertEqual(self.call.telnyx_delivery_failures, 1)
        self.assertEqual(self.call.telnyx_result, 'failed')
        self.assertEqual(self.call.telnyx_route_reason, 'unreachable')
        self.assertEqual((self.call.direction, self.root.technical_direction), ('incoming', 'inbound'))
        self.assertEqual((self.call.status, self.call.duration), ('completed', 4))
        self.assertFalse(self.call.routing_company_id or self.call.partner or self.call.handled_call)
        self.assertFalse(self.root.telnyx_fee_items or self.call.error_message)
        self.assertTrue(self.call.telnyx_delivery_checked)

    def test_mixed_delivery_and_success_do_not_hide_an_answer(self):
        self.call.answered_user = self.employee
        self.check()
        self.assertEqual(self.call.telnyx_result, 'answered')
        self.events.insert(1, self.instruction('second', False))
        self.pages = 2
        self.check()
        self.assertEqual(self.call.telnyx_delivery_state, 'mixed')
        self.assertEqual(self.call.telnyx_delivery_count, 2)
        self.assertEqual(self.call.telnyx_result, 'answered')
        self.assertEqual(self.call.direction, 'outgoing')
        self.events = self.events[1:]
        self.check()
        self.assertEqual(self.call.telnyx_delivery_state, 'delivered')
        self.assertFalse(self.call.telnyx_delivery_code or self.call.telnyx_delivery_failures)
        self.assertEqual(self.call.telnyx_result, 'answered')

    def test_missing_or_unrelated_events_do_not_overwrite_prior_evidence(self):
        self.check()
        original = deepcopy(self.events)
        for key, value in (('leg_id', 'unrelated'), ('id', 'end'), ('payload', {}),
                           ('webhook_delivery', {'status': 'delivered'}), ('failed', 'false')):
            self.events = deepcopy(original)
            self.events[0][key] = value
            with self.subTest(field=key), self.assertRaises(UserError):
                self.check()
        self.events = original
        self.events[0]['payload']['request']['body']['CallSid'] = 'another-sid'
        with self.assertRaises(UserError):
            self.check()
        self.events = [self.instruction('only', False)]
        with self.assertRaises(UserError):
            self.check()
        self.control['telnyx_session_id'] = 'two'
        with self.assertRaises(UserError):
            self.check()
        self.assertEqual(self.call.telnyx_delivery_code, '75000')
        self.assertEqual(self.call.telnyx_delivery_state, 'failed')

    def test_error_on_any_event_page_preserves_delivery_and_direction(self):
        self.pages = 2
        self.call.telnyx_delivery_state = 'late'
        for page in (1, 2):
            self.error_page = page
            with self.subTest(page=page), self.assertRaises(UserError):
                self.check()
            self.assertEqual(self.call.telnyx_delivery_state, 'late')
            self.assertFalse(self.call.telnyx_delivery_checked)
            self.assertEqual(self.call.direction, 'outgoing')
            self.assertFalse(self.root.technical_direction)

    def test_unrelated_parties_never_reclassify_an_outbound_leg(self):
        self.events = [self.instruction('ok', False), self.events[-1]]
        self.events[0]['payload']['request']['body']['To'] = '+12025550183'
        self.check()
        self.assertEqual(self.call.direction, 'outgoing')
        self.assertEqual(self.call.telnyx_result, 'unreachable')
        self.assertEqual(self.call.telnyx_delivery_state, 'delivered')
        self.assertFalse(self.root.technical_direction)

    def test_employee_unbound_copy_and_active_leg_are_blocked_before_lookup(self):
        self.call.answered_user = self.employee
        with self.assertRaises(AccessError):
            self.call.with_user(self.employee).action_check_telnyx_delivery()
        self.assertNotIn('telnyx_delivery_code', self.call.with_user(self.employee).fields_get())
        self.root.status = 'in-progress'
        with self.assertRaises(UserError):
            self.check()
        self.root.status = 'completed'
        self.env['ir.config_parameter'].sudo().set_param('connect_telnyx.provisioning_binding', False)
        with self.assertRaises(UserError):
            self.check()
        self.assertFalse(self.requests)
