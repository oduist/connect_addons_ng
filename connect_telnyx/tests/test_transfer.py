from datetime import timedelta
from unittest.mock import patch
from xml.etree import ElementTree

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxTransfer(TelnyxTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('telnyx_account_sid', 'test-account')
        cls.operator = cls._create_web_phone_user('tnx_operator')
        cls.target = cls._create_web_phone_user('tnx_recipient')
        cls.env['connect.telnyx.exten'].create({
            'number': '8250', 'dst': f'connect.user,{cls.target.id}',
        })
        cls.call = cls.env['connect.call'].create({
            'caller': '+12025550129', 'called': '+12025550130',
            'status': 'in-progress', 'direction': 'incoming',
            'called_users': [(4, cls.target.user.id), (4, cls.operator.user.id)],
        })
        cls.channels = cls.env['connect.channel']
        cls.parent = cls.channels.create({
            'sid': 'v3:parent', 'call': cls.call.id, 'technical_direction': 'inbound',
            'caller': cls.call.caller, 'called': cls.call.called, 'status': 'in-progress',
        })
        cls.child = cls.channels.create({
            'sid': 'v3:agent', 'call': cls.call.id, 'technical_direction': 'inbound',
            'parent_channel': cls.parent.id, 'called_user': cls.operator.user.id,
            'called_pbx_user': cls.operator.id, 'caller': cls.call.caller, 'status': 'in-progress',
            'called': cls.operator._telnyx_credential_uri(cls.operator.telnyx_client_username),
        })

    def transfer(self, number='8250', user=None):
        return self.channels.with_user(user or self.operator.user).forward_softphone_call({
            'channel_sid': self.child.sid, 'provider': 'telnyx', 'number': number})

    def test_exact_owner_and_one_redirect(self):
        with patch.object(type(self.settings), '_telnyx_api_request', return_value={'status': 'accepted'}) as send:
            with self.assertRaises(AccessError):
                self.transfer(user=self.target.user)
            self.assertTrue(self.transfer())
            with self.assertRaises(UserError):
                self.transfer()
        send.assert_called_once()
        self.assertIn('v3%3Aparent', send.call_args.args[1])
        dial = ElementTree.fromstring(send.call_args.kwargs['payload']['Texml']).find('Dial')
        self.assertEqual(dial.get('callerId'), self.call.caller)
        self.assertIn(self.target.telnyx_client_username, dial.findtext('Sip'))
        self.assertTrue(dial.get('action').endswith(f'/transfer/{self.child.id}'))
        self.assertEqual(self.child.telnyx_forward_to, '8250')

    def test_unavailable_stale_and_external_targets(self):
        with patch.object(type(self.settings), '_telnyx_api_request') as send:
            with self.assertRaises(UserError):
                self.transfer('+12025550125')
            self.target.telnyx_dnd_until = fields.Datetime.now() + timedelta(days=1)
            with self.assertRaises(UserError):
                self.transfer()
            self.child.status = 'completed'
            with self.assertRaises(UserError):
                self.transfer()
        send.assert_not_called()

    def test_return_once_on_failure(self):
        self.child.telnyx_forward_status = 'requested'
        data = {'CallSid': self.parent.sid, 'CallStatus': 'in-progress', 'DialCallStatus': 'busy'}
        result = str(self.channels._telnyx_transfer_result(self.child.id, data))
        self.assertIn(self.operator.telnyx_client_username, result)
        self.assertNotIn('/transfer/', result)
        self.assertIn('<Hangup', str(self.channels._telnyx_transfer_result(self.child.id, data)))

    def test_no_return_after_answer_or_parent_hangup(self):
        for parent, status in [('completed', 'no-answer'), ('in-progress', 'completed'),
                               ('in-progress', 'unknown')]:
            self.child.telnyx_forward_status = 'requested'
            result = self.channels._telnyx_transfer_result(self.child.id, {
                'CallSid': self.parent.sid, 'CallStatus': parent, 'DialCallStatus': status})
            self.assertNotIn('<Dial', str(result))

    def test_transfer_directory_is_minimal(self):
        items = self.operator.with_user(self.operator.user).telnyx_transfer_directory('8250')
        self.assertEqual(items, [{'id': self.target.id, 'name': self.target.name,
                                  'user_id': self.target.user.id, 'exten_number': '8250'}])

    def test_analysis_reclassifies_late_transfer_once(self):
        self.assertEqual(self.call.telnyx_result, 'active')
        self.call.write({'status': 'completed', 'answered_user': self.operator.user.id})
        self.assertEqual(self.call.telnyx_result, 'answered')
        for status, outcome in [('returned', 'returned'), ('answered', 'transferred')]:
            self.child.telnyx_forward_status = status
            self.assertEqual(self.call.telnyx_result, outcome)
            self.assertEqual(self.call._read_group(
                [('id', '=', self.call.id)], ['telnyx_result'], ['__count']), [(outcome, 1)])

    def test_analysis_without_price_or_employee(self):
        call = self.env['connect.call'].create({'status': 'completed'})
        self.channels.create({'sid': 'other-provider', 'call': call.id})
        self.assertFalse(call.telnyx_result)
        call.telnyx_logged = True
        self.assertEqual(call.telnyx_result, 'completed')
        call.telnyx_route_reason = 'unreachable'
        self.assertEqual(call.telnyx_result, 'unreachable')
        call.telnyx_voicemail_recording_id = 'message'
        self.assertEqual(call.telnyx_result, 'voicemail')
        call.answered_user = self.operator.user
        self.assertEqual(call.telnyx_result, 'answered')
        self.assertEqual(call.telnyx_route_reason, 'unreachable')

    def test_telnyx_analysis_action_keeps_unmatched_call(self):
        from odoo.tools.safe_eval import safe_eval
        action = self.env.ref('connect_telnyx.action_telnyx_report')
        domain = safe_eval(action.domain, {'allowed_company_ids': self.env.companies.ids})
        self.assertEqual(self.call.search(domain + [('id', '=', self.call.id)]), self.call)
