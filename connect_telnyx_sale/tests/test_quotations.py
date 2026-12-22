from unittest.mock import patch

from odoo.tests import tagged
from odoo.tests.common import new_test_user

from .common import SalesCase


@tagged('post_install', '-at_install')
class TestEmployeeQuotes(SalesCase):
    def setUp(self):
        super().setUp()
        self.user = new_test_user(self.env, login='quote-employee',
                                  groups='sales_team.group_sale_salesman,connect.group_user')
        self.employee = self.env['connect.user'].create({
            'user': self.user.id, 'telnyx_employee_phone': self.call.caller, 'telnyx_external_transfer': True})
        self.assistant = self.assistant.sudo()
        self.assistant.write({
            'receptionist_mode': 'employee', 'employee_profile': '4945ff81-d9f1-44ed-a20d-ecaf7e743a3a',
            'employee_ids': [(4, self.employee.id)], 'employee_company_id': self.env.company.id,
            'employee_quotes': True, 'employee_quote_calls': True, 'employee_quote_email': True})
        self.partner = self.env['res.partner'].create({
            'name': 'Voice buyer', 'email': 'buyer@example.com', 'phone': '+12025550155',
            'country_id': self.env.ref('base.us').id})
        self.order = self.env['sale.order'].create({
            'partner_id': self.partner.id, 'user_id': self.user.id,
            'order_line': [(0, 0, {'product_id': self.product.id, 'product_uom_qty': 3})]})
        self.order.state = 'sent'
        self.order.copy({'state': 'sent', 'user_id': self.env.user.id})
        self.assertFalse(self.tool('list_pending_quotations')['ok'])
        self.sms = self.startPatcher(patch.object(type(self.call), '_employee_sms',
                                                 return_value={'ok': True, 'status': 'code_sent'}))
        self.verify = self.startPatcher(patch.object(type(self.call), '_employee_verify', return_value=True))
        self.tool('request_employee_verification')
        self.assertTrue(self.tool('verify_employee_code', code='000000')['ok'])
        result = self.tool('list_pending_quotations')
        self.assertEqual([q['reference'] for q in result['quotations']], [self.order.name])
        self.selection = {'selection': result['selection'], 'position': 1}

    def tool(self, name, **values):
        return self.assistant._employee_dispatch(name, values, self.leg.sid)

    def test_selection_rechecked(self):
        self.assertTrue(self.tool('get_quotation_details', **self.selection)['ok'])
        self.assertFalse(self.tool('call_quotation_customer', phone=self.partner.phone, **self.selection)['ok'])
        self.order.user_id = self.env.user
        self.assertFalse(self.tool('get_quotation_details', **self.selection)['ok'])

    def test_call_requires_confirmation_and_closes_session(self):
        self.settings.set_param('telnyx_account_sid', 'account-test')
        self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+12025550188', 'friendly_name': 'Default', 'is_default': True})
        token = self.tool('call_quotation_customer', **self.selection)['confirmation']
        with patch.object(type(self.settings), '_telnyx_api_request', return_value={}) as api:
            for expected in (True, False):
                self.assertEqual(self.tool('call_quotation_customer', confirmation=token, **self.selection)['ok'],
                                 expected)
            self.assertEqual(api.call_count, 1)
            self.assertIn(self.partner.phone_sanitized, api.call_args.kwargs['payload']['Texml'])

    def test_email_confirms_one_recipient_once(self):
        self.assertEqual(self.tool('send_quotation', **self.selection)['recipient'], self.partner.email)
        self.assertTrue(self.tool('send_quotation', request_code=True, **self.selection)['ok'])
        result = self.tool('send_quotation', code='012345', **self.selection)
        self.assertEqual(result['status'], 'queued')
        self.assertFalse(self.tool('send_quotation', code='012345', **self.selection)['ok'])
        mail = self.env['mail.mail'].search([('model', '=', 'sale.order'), ('res_id', '=', self.order.id),
                                             ('email_to', '=', self.partner.email)])
        self.assertEqual(len(mail), 1)
        self.assertFalse(mail.recipient_ids or mail.email_cc)
