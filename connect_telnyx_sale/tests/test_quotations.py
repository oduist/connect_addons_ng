import base64
import json
import time
from datetime import timedelta
from unittest.mock import patch

from nacl.signing import SigningKey

from odoo import fields
from odoo.tests import HttpCase, tagged
from odoo.tests.common import new_test_user

from .common import SalesCase


@tagged('post_install', '-at_install')
class TestEmployeeQuotes(SalesCase, HttpCase):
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
        self.key = SigningKey.generate()
        self.settings.telnyx_public_key = base64.b64encode(bytes(self.key.verify_key)).decode()
        self.verifications = []
        self.startPatcher(patch.object(type(self.settings), '_telnyx_api_request', side_effect=self.api))
        self.assertFalse(self.tool('list_pending_quotations')['ok'])
        self.assertTrue(self.tool('request_employee_verification')['ok'])
        self.assertTrue(self.tool('verify_employee_code', code='000000')['ok'])
        result = self.tool('list_pending_quotations')
        self.assertEqual([q['reference'] for q in result['quotations']], [self.order.name])
        self.selection = {'selection': result['selection'], 'position': 1}

    def tool(self, name, **values):
        body = json.dumps(values).encode()
        timestamp = str(int(time.time()))
        signature = self.key.sign(timestamp.encode() + b'|' + body).signature
        headers = {'Content-Type': 'application/json', 'x-telnyx-call-control-id': self.leg.sid,
                   'telnyx-timestamp': timestamp, 'telnyx-signature-ed25519': base64.b64encode(signature).decode(),
                   'X-Odoo-Telnyx-Token': self.assistant.tool_token}
        return self.url_open('/telnyx/webhook/assistant/%s/tool/%s' % (self.assistant.id, name),
                             headers=headers, data=body).json()

    def api(self, method, path, payload=None, **kw):
        if method == 'GET':
            return {'data': {'id': self.assistant.employee_profile, 'daily_spend_limit_enabled': True,
                             'daily_spend_limit': 2, 'sms': {'code_length': 6, 'whitelisted_destinations': ['US']}}}
        if path == 'verifications/sms':
            self.assertEqual(payload['phone_number'], self.call.caller)
            sid = '4945ff81-d9f1-44ed-a20d-ecaf7e743a3%d' % len(self.verifications)
            self.verifications.append(sid)
            return {'data': dict(payload, id=sid, status='pending', type='sms')}
        self.assertEqual(path, 'verifications/%s/actions/verify' % self.verifications[-1])
        code = {1: '000000', 2: '012345'}.get(len(self.verifications), '654321')
        return {'data': {'response_code': 'accepted' if payload['code'] == code else 'rejected',
                         'phone_number': self.call.caller}}

    def test_employee_reassignment_requires_reenrollment(self):
        replacement = new_test_user(self.env, login='quote-next',
                                    groups='sales_team.group_sale_salesman,connect.group_user')
        self.employee.with_context(skip_telnyx_sync=True).write({'user': replacement.id})
        self.assertFalse(self.employee.telnyx_employee_phone)
        self.assertFalse(self.tool('request_employee_verification')['ok'])
        self.assertFalse(self.tool('list_pending_quotations')['ok'])
        self.assertEqual(len(self.verifications), 1)
        self.employee.telnyx_employee_phone = '+12025550199'
        self.call.caller = self.employee.telnyx_employee_phone
        self.leg.caller = self.call.caller
        self.call._store_voice_state(telnyx_employee_session=False)
        self.assertTrue(self.tool('request_employee_verification')['ok'])
        self.assertTrue(self.tool('verify_employee_code', code='012345')['ok'])

    def test_replaced_root_closes_employee_access(self):
        self.call.telnyx_call_sid = self.leg.sid
        self.assertTrue(self.tool('list_pending_quotations')['ok'])
        self.call.telnyx_call_sid = 'replacement'
        self.assertTrue(self.call.telnyx_employee_session['closed'])
        for name in ('list_pending_quotations', 'request_employee_verification'):
            self.assertFalse(self.tool(name)['ok'])
        self.call.telnyx_call_sid = self.leg.sid
        self.assertFalse(self.tool('list_pending_quotations')['ok'])
        self.assertEqual(len(self.verifications), 1)

    def test_empty_email_arguments_only_preview_the_recipient(self):
        for empty in ({'request_code': False}, {'code': ''}, {'request_code': False, 'code': ''}):
            result = self.tool('send_quotation', **empty, **self.selection)
            self.assertEqual((result.get('status'), result.get('recipient')), ('confirm_email', self.partner.email))
        self.assertEqual(len(self.verifications), 1)
        self.assertEqual(self.tool('send_quotation', request_code=True, code='', **self.selection)['status'], 'code_sent')
        self.assertEqual(self.tool('send_quotation', request_code=False, code='012345', **self.selection)['status'],
                         'queued')

    def test_late_confirmation_preserves_full_code_lifetime(self):
        now = fields.Datetime.now()
        self.assertEqual(self.tool('send_quotation', **self.selection)['recipient'], self.partner.email)
        with patch.object(fields.Datetime, 'now', return_value=now + timedelta(seconds=230)):
            self.assertTrue(self.tool('send_quotation', request_code=True, **self.selection)['ok'])
        with patch.object(fields.Datetime, 'now', return_value=now + timedelta(seconds=250)):
            self.assertEqual(self.tool('send_quotation', code='012345', **self.selection)['status'], 'queued')
            self.assertFalse(self.tool('send_quotation', code='012345', **self.selection)['ok'])
        self.assertEqual(len(self.verifications), 2)

    def test_email_code_follows_login_after_an_earlier_call(self):
        tools = {'list_pending_quotations', 'get_quotation_details', 'call_quotation_customer', 'send_quotation'}
        self.assertLessEqual(tools, self.assistant._local_voice_writes())
        earlier = self.env['connect.call'].create({
            'caller': self.call.caller, 'called': self.call.called, 'direction': 'incoming', 'status': 'completed'})
        earlier.sudo()._store_voice_state(telnyx_employee_session={
            'closed': True, 'sms': [fields.Datetime.to_string(fields.Datetime.now() - timedelta(minutes=20))]})
        self.assertEqual(self.tool('send_quotation', **self.selection)['recipient'], self.partner.email)
        # The sign-in SMS of this call is seconds old, yet its first approval needs no pause.
        self.assertEqual(self.tool('send_quotation', request_code=True, **self.selection)['status'], 'code_sent')
        self.assertEqual(len(self.verifications), 2)
        later = fields.Datetime.now() + timedelta(seconds=190)
        with patch.object(fields.Datetime, 'now', return_value=later):
            self.assertEqual(self.tool('send_quotation', **self.selection)['recipient'], self.partner.email)
            # The earlier call, this sign-in and this approval spent the hourly allowance.
            self.assertEqual(self.tool('send_quotation', request_code=True, **self.selection)['error'], 'sms_limit')
        self.assertEqual(len(self.verifications), 2)

    def test_renew_expired_code_after_reconfirming_recipient(self):
        self.assertEqual(self.tool('send_quotation', **self.selection)['recipient'], self.partner.email)
        self.assertTrue(self.tool('send_quotation', request_code=True, **self.selection)['ok'])
        self.assertFalse(self.tool('send_quotation', request_code=True, **self.selection)['ok'])
        later = fields.Datetime.now() + timedelta(seconds=190)
        with patch.object(fields.Datetime, 'now', return_value=later):
            self.assertFalse(self.tool('send_quotation', code='012345', **self.selection)['ok'])
            self.assertEqual(self.tool('send_quotation', **self.selection)['recipient'], self.partner.email)
            self.assertTrue(self.tool('send_quotation', request_code=True, **self.selection)['ok'])
            self.assertEqual(len(self.verifications), 3)
            self.assertFalse(self.tool('send_quotation', code='012345', **self.selection)['ok'])
            self.assertEqual(self.tool('send_quotation', code='654321', **self.selection)['status'], 'queued')
            self.assertFalse(self.tool('send_quotation', code='654321', **self.selection)['ok'])
        self.assertEqual(self.env['mail.mail'].search_count([
            ('model', '=', 'sale.order'), ('res_id', '=', self.order.id), ('email_to', '=', self.partner.email)]), 1)

    def test_sms_error_cannot_authorize_email(self):
        self.tool('send_quotation', **self.selection)
        self.assertTrue(self.tool('send_quotation', request_code=True, **self.selection)['ok'])
        result = {'data': {'response_code': 'accepted', 'phone_number': self.call.caller, 'errors': ['refused']}}
        with patch.object(type(self.settings), '_telnyx_api_request', return_value=result):
            self.assertFalse(self.tool('send_quotation', code='012345', **self.selection)['ok'])

    def test_quote_date_in_employee_timezone(self):
        self.user.tz = 'America/New_York'
        for hour, day in ((0, '09'), (6, '10')):
            self.order.date_order = f'2026-03-10 {hour:02}:30:00'
            result = self.tool('list_pending_quotations')
            details = self.tool('get_quotation_details', selection=result['selection'], position=1)
            for row in (result['quotations'][0], details):
                self.assertEqual(row['date'], '2026-03-' + day)
                self.assertEqual(row['valid_until'], fields.Date.to_string(self.order.validity_date))

    def test_list_filters_and_tool_defaults(self):
        tool = next(t['webhook'] for t in self.assistant._employee_tools()
                    if t['webhook']['name'] == 'list_pending_quotations')
        self.assertEqual(set(tool['body_parameters']['required']), {'minimum_days', 'sort'})
        for days, sort in [(None, None), ('', ''), ('0', 'oldest'), (0, 'highest')]:
            result = self.tool('list_pending_quotations', minimum_days=days, sort=sort)
            self.assertEqual([q['reference'] for q in result['quotations']], [self.order.name])
        self.assertEqual(self.tool('list_pending_quotations', minimum_days='7')['quotations'], [])
        for bad in [True, False, -1, 3651, '3651', '1.0', '1e2', [], {}]:
            self.assertFalse(self.tool('list_pending_quotations', minimum_days=bad)['ok'])
        self.assertFalse(self.tool('list_pending_quotations', sort='unsorted')['ok'])
        self.assertFalse(self.tool('list_pending_quotations', user_id=self.env.uid)['ok'])

    def test_customer_tool_isolation_and_stale_selection(self):
        self.assertFalse(self.tool('lookup_catalog_product', reference='CH-42')['ok'])
        self.assertTrue(self.tool('list_pending_quotations')['ok'])
        self.assertFalse(self.tool('get_quotation_details', **self.selection)['ok'])

    def test_changed_recipient_invalidates_sms(self):
        self.tool('send_quotation', **self.selection)
        self.assertTrue(self.tool('send_quotation', request_code=True, **self.selection)['ok'])
        self.partner.email = 'changed@example.com'
        self.assertFalse(self.tool('send_quotation', code='012345', **self.selection)['ok'])


    def test_expiry_matches_sales_across_timezones(self):
        today = fields.Date.today()
        for offset, zone in ((-1, 'America/New_York'), (1, 'Pacific/Auckland')):
            self.user.tz = zone
            with patch.object(fields.Date, 'context_today', return_value=today + timedelta(days=offset)):
                # Odoo 20 Sales expires quotations on the reader's own date.
                self.order.validity_date = today + timedelta(days=offset)
                self.assertFalse(self.order.is_expired)
                listed = self.tool('list_pending_quotations')
                self.assertEqual(len(listed['quotations']), 1)
                self.order.validity_date = today + timedelta(days=offset - 1)
                self.assertTrue(self.order.is_expired)
                self.assertFalse(self.tool('get_quotation_details', selection=listed['selection'], position=1)['ok'])
                self.assertEqual(self.tool('list_pending_quotations')['quotations'], [])

    def test_selection_rechecked(self):
        self.assertTrue(self.tool('get_quotation_details', **self.selection)['ok'])
        self.assertFalse(self.tool('call_quotation_customer', phone=self.partner.phone, **self.selection)['ok'])
        self.order.user_id = self.env.user
        self.assertFalse(self.tool('get_quotation_details', **self.selection)['ok'])

    def _confirmed_dial(self, response, expected):
        self.settings.set_param('telnyx_account_sid', 'account-test')
        self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+12025550188', 'friendly_name': 'Default', 'is_default': True})
        token = self.tool('call_quotation_customer', **self.selection)['confirmation']
        with patch.object(type(self.settings), '_telnyx_api_request', return_value=response) as api:
            self.assertEqual(self.tool('call_quotation_customer', confirmation=token, **self.selection), expected)
            self.assertFalse(self.tool('call_quotation_customer', confirmation=token, **self.selection).get('ok'))
            self.assertEqual(self.call.telnyx_dial_quotation_id, self.order)
            api.assert_called_once()
            self.assertIn(self.partner.phone_sanitized, api.call_args.kwargs['payload']['Texml'])

    def test_call_requires_confirmation_and_closes_session(self):
        self._confirmed_dial({}, {'ok': True, 'status': 'dial_requested'})

    def test_rejected_dial_is_unconfirmed_and_cannot_replay(self):
        self._confirmed_dial({'errors': [{'code': 'rejected'}]}, {'ok': False, 'error': 'transfer_unconfirmed'})

    def test_email_confirms_one_recipient_once(self):
        self.assertEqual(self.tool('send_quotation', **self.selection)['recipient'], self.partner.email)
        self.assertTrue(self.tool('send_quotation', request_code=True, **self.selection)['ok'])
        self.assertEqual(len(self.verifications), 2)
        self.assertFalse(self.tool('send_quotation', code='000000', **self.selection)['ok'])
        result = self.tool('send_quotation', code='012345', **self.selection)
        self.assertEqual(result['status'], 'queued')
        self.assertFalse(self.tool('send_quotation', code='012345', **self.selection)['ok'])
        mail = self.env['mail.mail'].search([('model', '=', 'sale.order'), ('res_id', '=', self.order.id),
                                             ('email_to', '=', self.partner.email)])
        self.assertEqual(len(mail), 1)
        self.assertFalse(mail.recipient_ids or mail.email_cc)
