from odoo.addons.connect import compat
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged

from ..models.number_catalog import money
from ..models.number_order import EVENT, LINE, ORDER
from ..models.queue_agent import SIGNED_DOMAIN
from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestNumberOrder(TelnyxTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('telnyx_account_sid', 'org-19')
        cls.settings.set_param('telnyx_allow_orders', False)
        cls.orders = cls.env[ORDER]
        cls.employee = cls._create_web_phone_user('catalog_employee')
        cls._grant_group(cls.employee.user, 'connect.group_user')
        cls.admin = new_test_user(cls.env, login='order_manager', groups='base.group_user,connect.group_admin')
        cls.phones = ['+12025550101', '+12025550102']

    def setUp(self):
        super().setUp()
        self.costs = {n: {'upfront_cost': '0.12500', 'monthly_cost': '1.00001', 'currency': 'USD'}
                      for n in self.phones}
        self.posts = []
        self.actions = []
        self.balance = '15'
        self.payment_result = None
        self.found = []
        mock = patch.object(type(self.settings), '_telnyx_api_request', side_effect=self.carrier)
        mock.start()
        self.addCleanup(mock.stop)

    def carrier(self, method, path, payload=None, params=None, **kw):
        self.actions.append((method, path, params))
        if method == 'POST':
            self.posts.append((path, payload))
            if self.payment_result is None:
                raise ValidationError('The provider timed out after payment.')
            return self.payment_result
        self.assertEqual(method, 'GET')
        if path == 'available_phone_numbers':
            return {'data': [{'phone_number': n, 'phone_number_type': 'local',
                              'cost_information': cost, 'features': [{'name': 'voice'}, {'name': 'sms'}]}
                             for n, cost in self.costs.items()]}
        if path == 'balance':
            return {'data': {'available_credit': self.balance, 'currency': 'USD'}}
        if path == 'whoami':
            return {'data': {'organization_id': 'org-19'}}
        if path == 'regulatory_requirements':
            return {'data': []}
        if path == 'country_coverage/countries/US':
            return {'data': {'United States': {'phone_number_type': ['local'],
                                                'local': {'features': ['voice', 'sms']}}}}
        if path == 'number_orders':
            return {'data': self.found}
        if path == 'number_orders/order-19':
            return self.found[0] if 'data' in self.found[0] else {'data': self.found[0]}
        if path == 'advanced_orders':
            return {'data': self.found}
        self.fail('Unexpected provider request: %s' % path)

    def cart(self):
        action = self.orders.with_user(self.admin).create_cart('US', 'local', self.phones)
        return self.orders.browse(action['res_id']).with_user(self.admin)

    def confirm(self, order):
        self.settings.set_param('telnyx_allow_orders', True)
        order.confirmation = order.challenge
        order.action_confirm()

    def result(self, order, outcomes):
        return {'id': 'order-19', 'customer_reference': order.reference,
                'status': 'pending' if 'pending' in outcomes else 'success',
                'phone_numbers': [{'id': 'item-%d' % i, 'phone_number': self.phones[i], 'status': status}
                                  for i, status in enumerate(outcomes)]}

    def test_catalog_filters_prices_and_quote_no_side_effects(self):
        info = self.settings.telnyx_catalog_info('US')
        self.assertEqual(info['coverage']['local'], ['voice', 'sms'])
        self.assertFalse(info['enabled'])
        rows = self.settings.telnyx_catalog_search('US', 'local', '55', '01', '202', ['voice', 'sms'], 2)
        params = self.actions[-1][2]
        self.assertEqual(params['filter[phone_number][starts_with]'], '55')
        self.assertEqual(params['filter[phone_number][ends_with]'], '01')
        self.assertEqual(params['filter[consecutive]'], 2)
        self.assertEqual(params['filter[features][]'], ['sms', 'voice'])
        self.assertEqual(len(rows), 2)
        order = self.cart()
        self.assertEqual((order.upfront, order.monthly, order.currency), ('0.25000', '2.00002', 'USD'))
        self.assertEqual(order.event_ids.kind, 'quoted')
        self.assertEqual(self.actions[-1][2]['filter[phone_number][starts_with]'], '2025550102')
        order.confirmation = order.challenge
        with self.assertRaises(UserError):
            order.action_confirm()
        self.assertFalse(self.posts)

    def test_access_and_immutable_history(self):
        order = self.cart()
        for model in (ORDER, LINE, EVENT):
            self.assertFalse(compat.has_access(self.env[model].with_user(self.employee.user), 'read'))
        reader = self.settings.with_user(self.employee.user)
        with self.assertRaises(AccessError):
            reader.telnyx_catalog_info('US')
        with self.assertRaises(AccessError):
            reader.telnyx_catalog_search('US', 'local')
        with self.assertRaises(AccessError):
            self.orders.with_user(self.employee.user).create_cart('US', 'local', self.phones)
        for action in (lambda: order.write({'state': 'confirmed'}), order.unlink,
                       lambda: order.line_ids.write({'upfront': '0'}), order.line_ids.unlink,
                       lambda: order.event_ids.write({'kind': 'failed'}), order.event_ids.unlink,
                       lambda: self.orders.create({'state': 'confirmed'})):
            with self.assertRaises(AccessError):
                action()
        company = self.env['res.company'].create({'name': 'Other inventory'})
        order.sudo()._change(company_id=company.id)
        self.assertFalse(compat.has_access(order, 'read'))
        self.assertFalse(compat.has_access(order.sudo().line_ids.with_user(self.admin), 'read'))

    def test_invalid_missing_mixed_and_unknown_prices(self):
        for invalid in [None, '', 'nan', 'Infinity', '-1']:
            self.assertIs(money(invalid), False)
        self.assertEqual(money('0.00'), '0.00')
        for phones in [[], self.phones * 2, ['+12025550999'], ['011555'], ['+442012345678']]:
            with self.assertRaises(UserError):
                self.orders.create_cart('US', 'local', phones)
        self.costs[self.phones[1]]['currency'] = 'EUR'
        with self.assertRaises(ValidationError):
            self.cart()
        self.costs[self.phones[1]]['monthly_cost'] = None
        with self.assertRaises(UserError):
            self.cart()
        self.assertFalse(self.posts)

    def test_change_in_price_invalidates_confirmation(self):
        order = self.cart()
        old = order.challenge
        self.costs[self.phones[0]]['monthly_cost'] = '2.99'
        self.confirm(order)
        self.assertEqual(order.state, 'changed')
        self.assertFalse(order.confirmation)
        order.action_refresh_quote()
        self.assertNotEqual(order.challenge, old)
        self.assertEqual(order.monthly, '3.99001')
        order.confirmation = old
        with self.assertRaises(UserError):
            order.action_confirm()
        self.confirm(order)
        self.assertEqual(order.state, 'confirmed')
        self.costs[self.phones[0]]['monthly_cost'] = '4.99'
        self.assertFalse(order._claim())
        self.assertEqual(order.state, 'changed')
        self.assertFalse(order.line_ids.filtered('reserved_phone'))
        self.assertFalse(self.posts)

    def test_final_price_or_balance_error_stops_purchase_despite_matching_data(self):
        order = self.cart()
        for endpoint in ('available_phone_numbers', 'balance'):
            def conflict(method, path, **kwargs):
                result = self.carrier(method, path, **kwargs)
                if path == endpoint:
                    result['errors'] = [{'code': 'unconfirmed'}]
                return result

            self.confirm(order)
            self.assertEqual(order.state, 'confirmed')
            with patch.object(type(self.settings), '_telnyx_api_request', side_effect=conflict):
                if order._claim():
                    order._send_claimed()
            self.assertFalse(self.posts)
            self.assertEqual(order.state, 'changed')
            self.assertFalse(order.line_ids.filtered('reserved_phone'))
            order.action_refresh_quote()
        self.confirm(order)
        self.assertTrue(order._claim())

    def test_malformed_carrier_data_stops_only_the_claimed_order(self):
        order = self.cart()
        self.confirm(order)
        with patch.object(type(self.settings), '_catalog_exact', side_effect=AttributeError('malformed')):
            self.assertFalse(order._claim())
        self.assertEqual(order.state, 'changed')
        self.assertFalse(order.line_ids.filtered('reserved_phone'))
        self.assertFalse(self.posts)

    def test_expired_quote_and_insufficient_credit(self):
        order = self.cart()
        order._change(quoted_until=fields.Datetime.now() - timedelta(seconds=1))
        self.confirm(order)
        self.assertEqual(order.state, 'changed')
        order.action_refresh_quote()
        self.balance = '0.01'
        self.confirm(order)
        self.assertEqual(order.state, 'changed')
        self.assertFalse(self.posts)

    def test_one_claim_for_double_click_and_duplicate_cart(self):
        first, second = self.cart(), self.cart()
        self.confirm(first)
        with self.assertRaises(UserError):
            first.action_confirm()
        with self.assertRaises(UserError):
            self.confirm(second)
        first.action_cancel()
        self.confirm(second)
        self.assertTrue(second._claim())
        self.assertFalse(second._claim())
        with self.assertRaises(UserError):
            second.action_cancel()
        self.payment_result = {'data': self.result(second, ['success', 'failure'])}
        second._send_claimed()
        second._send_claimed()
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(second.state, 'partial')
        self.assertFalse(second.next_check)
        self.assertFalse(second.line_ids[1].reserved_phone)
        self.assertEqual(self.posts[0][1]['customer_reference'], second.reference)
        self.assertEqual(self.posts[0][1]['phone_numbers'], [{'phone_number': n} for n in self.phones])

    def test_conflicting_order_receipts_never_settle_or_repeat_purchase(self):
        order = self.cart()
        self.confirm(order)
        self.assertTrue(order._claim())
        result = self.result(order, ['success', 'success'])
        self.payment_result = {'data': result, 'errors': ['conflict']}
        order._send_claimed()
        self.assertEqual(order.state, 'review')
        self.assertTrue(all(order.line_ids.mapped('reserved_phone')))
        order._change(carrier_id=result['id'])
        self.found = [self.payment_result]
        order.action_reconcile()
        self.assertEqual(order.state, 'review')
        self.found = [result]
        order.action_reconcile()
        self.assertEqual(order.state, 'succeeded')
        self.assertEqual(len(self.posts), 1)

    def test_rechecking_a_settled_partial_order_cannot_reopen_it(self):
        order = self.cart()
        self.confirm(order)
        self.assertTrue(order._claim())
        self.payment_result = {'data': self.result(order, ['success', 'failure'])}
        order._send_claimed()
        with patch.object(type(order), '_lookup', side_effect=UserError('timeout')) as lookup:
            order.action_reconcile()
        lookup.assert_not_called()
        self.assertEqual(order.state, 'partial')
        self.assertFalse(order.next_check)
        self.assertEqual(len(self.posts), 1)

    def test_order_cancelled_at_telnyx_settles_and_releases_numbers(self):
        order = self.cart()
        self.confirm(order)
        self.assertTrue(order._claim())
        self.payment_result = {'data': self.result(order, ['pending', 'pending'])}
        order._send_claimed()
        self.assertEqual(order.state, 'submitted')
        self.found = [dict(self.result(order, ['cancelled', 'cancelled']), status='cancelled')]
        order.action_reconcile()
        self.assertEqual((order.state, order.carrier_status), ('failed', 'cancelled'))
        self.assertFalse(order.next_check or order.line_ids.filtered('reserved_phone'))
        self.assertEqual(len(self.posts), 1)
        self.confirm(self.cart())

    def test_deleted_numbers_settle_a_pending_order(self):
        order = self.cart()
        self.confirm(order)
        self.assertTrue(order._claim())
        self.payment_result = {'data': self.result(order, ['success', 'pending'])}
        order._send_claimed()
        self.assertEqual(order.state, 'partial')
        self.found = [dict(self.result(order, ['deleted', 'deleted']), status='deleted')]
        order.action_reconcile()
        self.assertEqual(order.line_ids.mapped('carrier_status'), ['success', 'failure'])
        self.assertFalse(order.next_check or order.line_ids[1].reserved_phone)

    def test_unconfirmed_account_stops_purchase(self):
        order = self.cart()
        self.confirm(order)
        self.assertTrue(order._claim())
        reply = {'data': {'organization_id': 'org-19', 'errors': ['unconfirmed']}}
        with patch.object(type(self.settings), '_telnyx_api_request', return_value=reply) as api:
            order._send_claimed()
        api.assert_called_once_with('GET', 'whoami', timeout=8)
        self.assertEqual(order.state, 'changed')
        self.assertFalse(order.line_ids.filtered('reserved_phone'))

    def test_failure_before_payment_releases_claim(self):
        order = self.cart()
        self.confirm(order)
        self.assertTrue(order._claim())
        self.settings.set_param('telnyx_allow_orders', False)
        order._send_claimed()
        self.assertEqual(order.state, 'changed')
        self.assertFalse(order.next_check or order.line_ids.filtered('reserved_phone'))
        self.assertFalse(self.posts)
        order.action_refresh_quote()
        self.confirm(order)
        self.assertTrue(order._claim())

    def test_timeout_after_payment_only_reconciles(self):
        order = self.cart()
        self.confirm(order)
        order._claim()
        order._send_claimed()
        self.assertEqual(order.state, 'review')
        order.action_reconcile()
        self.assertEqual(order.state, 'review')
        self.found = [self.result(order, ['success', 'pending'])]
        order.action_reconcile()
        self.assertEqual(self.actions[-1][2]['filter[customer_reference]'], order.reference)
        self.assertEqual(order.state, 'partial')
        self.found = [self.result(order, ['success', 'success'])]
        order.action_reconcile()
        self.assertEqual(order.state, 'succeeded')
        self.assertEqual(len(self.posts), 1)
        self.assertFalse(order._claim())

    def test_sparse_failure_keeps_unknown_lines_locked_until_verified(self):
        order = self.cart()
        self.confirm(order)
        self.assertTrue(order._claim())
        result = self.result(order, ['failure', 'success'])
        first, second = result['phone_numbers']
        self.payment_result = {'data': dict(result, status='failure', phone_numbers=[first])}
        order._send_claimed()
        self.assertEqual(order.state, 'partial')
        self.assertTrue(order.next_check)
        self.assertEqual(order.line_ids[1].reserved_phone, self.phones[1])
        self.assertEqual(order.line_ids[1].carrier_status, 'pending')
        self.assertFalse(order._apply_result(dict(result, phone_numbers=[dict(second, id=first['id'])])))
        self.found = [dict(result, phone_numbers=[second])]
        order.action_reconcile()
        self.assertEqual(order.line_ids.mapped('carrier_status'), ['failure', 'success'])
        self.assertFalse(order.next_check)
        self.assertEqual(len(self.posts), 1)

    def test_invalid_second_item_cannot_release_first_reservation(self):
        order = self.cart()
        self.confirm(order)
        self.assertTrue(order._claim())
        data = self.result(order, ['failure', 'pending'])
        first, second = data['phone_numbers']
        for invalid in [None, dict(second, status='unknown'), dict(second, id=first['id']),
                        dict(second, phone_number=first['phone_number']), dict(second, country_code='PL')]:
            self.assertFalse(order._apply_result(dict(data, phone_numbers=[first, invalid])))
            self.assertEqual(order.line_ids.mapped('reserved_phone'), self.phones)
            self.assertFalse(order.line_ids.filtered('carrier_status'))
        self.assertFalse(order._apply_result(dict(data, phone_numbers_count=1)))
        self.assertTrue(order._apply_result(data))
        self.assertFalse(order.line_ids[0].reserved_phone)
        self.assertEqual(order.line_ids[1].reserved_phone, self.phones[1])
        self.assertEqual(order.state, 'partial')

    def test_signed_webhook_only_requests_a_read(self):
        order = self.cart()
        self.confirm(order)
        self.assertTrue(order._claim())
        self.payment_result = {'data': self.result(order, ['pending', 'pending'])}
        order._send_claimed()
        payload = {'data': {'event_type': 'number_order.complete', 'id': 'notif-19',
                            'payload': {'id': order.carrier_id, 'status': 'success'}}}
        self.orders._on_order_notification(payload)
        self.assertNotIn('callback', order.event_ids.mapped('kind'))
        service = self.orders.with_user(self.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)
        service._on_order_notification(payload)
        service._on_order_notification(payload)
        self.assertEqual(order.event_ids.mapped('kind').count('callback'), 1)
        self.assertEqual(order.state, 'submitted')
        self.assertEqual(len(self.posts), 1)

    def test_special_timeout_checks_all_pages_before_linking(self):
        order = self.orders.browse(self.orders.create_request('US', 'local', 1)['res_id'])
        self.confirm(order)
        self.assertTrue(order._claim())
        order._send_claimed()
        self.assertEqual(order.state, 'review')
        match = {'id': 'adv-2', 'customer_reference': order.reference, 'status': 'processing'}
        first = {'id': 'adv-1', 'customer_reference': order.reference, 'status': 'processing'}

        def pages(method, path, params=None, **kw):
            self.assertEqual(method, 'GET')
            if path == 'whoami':
                return self.carrier(method, path)
            self.assertEqual(path, 'advanced_orders')
            page = params.get('page[number]', 1)
            return {'data': [first if page == 1 else match], 'meta': {
                'page_number': page, 'page_size': 1, 'total_pages': 2, 'total_results': 2}}

        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=pages):
            order.action_reconcile()
            self.assertFalse(order.carrier_id)
            first['customer_reference'] = 'another'
            order.action_reconcile()
        self.assertEqual(order.carrier_id, 'adv-2')
        self.assertEqual(order.state, 'submitted')
        self.assertEqual(len(self.posts), 1)

    def test_special_request_only_submits_after_confirmation(self):
        action = self.orders.create_request('PL', 'local', 2, '22', ['voice'], 'Local coverage')
        order = self.orders.browse(action['res_id'])
        self.assertFalse(self.posts)
        self.confirm(order)
        self.assertTrue(order._claim())
        self.payment_result = {'id': 'advanced-19', 'customer_reference': order.reference, 'status': 'processing'}
        order._send_claimed()
        self.assertEqual(order.state, 'submitted')
        self.assertEqual(self.posts[0][0], 'advanced_orders')
        self.assertEqual(self.posts[0][1]['quantity'], 2)

    def test_note_and_confirmation_save_together_on_a_special_request(self):
        action = self.orders.create_request('PL', 'local', 2, '22', ['voice'], 'Local coverage')
        order = self.orders.browse(action['res_id']).with_user(self.admin)
        order.write({'case_note': 'Call the customer first', 'confirmation': order.challenge})
        self.assertEqual((order.case_note, order.confirmation), ('Call the customer first', order.challenge))
        with self.assertRaises(UserError):
            order.write({'case_note': 'x' * 501, 'confirmation': order.challenge})
        with self.assertRaises(AccessError):
            order.write({'case_note': 'Note', 'state': 'confirmed'})
        with self.assertRaises(UserError):
            self.cart().write({'case_note': 'Note', 'confirmation': 'BUY'})
        order.action_cancel()
        order.write({'case_note': 'Canceled by the customer'})
        with self.assertRaises(UserError):
            order.write({'case_note': 'Note', 'confirmation': 'REQUEST'})

    def test_restored_or_disabled_database_cannot_submit(self):
        order = self.cart()
        self.confirm(order)
        self.settings.set_param('telnyx_allow_orders', False)
        self.assertFalse(order._claim())
        self.assertEqual(order.state, 'changed')
        order.action_refresh_quote()
        self.confirm(order)
        self.env['ir.config_parameter'].sudo().set_param('connect.api_url', 'https://clone.example.test')
        self.assertFalse(order._claim())
        self.assertFalse(self.posts)
