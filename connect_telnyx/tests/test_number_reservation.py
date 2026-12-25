from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged

from ..models.number_order import ORDER
from ..models.number_reservation import outcome, receipt
from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestNumberReservation(TelnyxTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('telnyx_account_sid', 'reservation-account')
        cls.settings.set_param('telnyx_allow_orders', False)
        cls.settings.set_param('telnyx_allow_reservations', True)
        cls.admin = new_test_user(cls.env, login='hold_admin', groups='base.group_user,connect.group_admin')
        cls.user = new_test_user(cls.env, login='hold_user', groups='base.group_user,connect.group_user')
        cls.orders = cls.env[ORDER].with_user(cls.admin)
        cls.numbers = ['+12025550183', '+12025550184']

    def setUp(self):
        super().setUp()
        self.api = self.startPatcher(patch.object(type(self.settings), '_telnyx_api_request', side_effect=self.carrier))
        self.eligible = True
        self.cost = '1.50'
        self.requests = []
        self.timeout = False
        self.remote = None
        self.offer = self.cart()

    def cart(self):
        return self.orders.browse(self.orders.create_cart('US', 'local', self.numbers)['res_id'])

    def carrier(self, method, path, **kwargs):
        if method == 'POST':
            self.requests.append((path, kwargs.get('payload')))
            if path == 'number_reservations':
                body = kwargs['payload']
                self.remote = {'id': 'reserved-12', 'customer_reference': body['customer_reference'],
                               'status': 'success', 'phone_numbers': [
                                   dict(n, status='success', expired_at=self.until(30 + i))
                                   for i, n in enumerate(body['phone_numbers'])]}
            elif path == 'number_reservations/reserved-12/actions/extend':
                for row in self.remote['phone_numbers']:
                    row['expired_at'] = self.until(60)
            else:
                self.fail('No purchase or other change expected: %s' % path)
            if self.timeout:
                raise UserError('Unconfirmed')
            return {'data': deepcopy(self.remote)}
        self.assertEqual(method, 'GET')
        if path == 'whoami':
            return {'data': {'organization_id': 'reservation-account'}}
        if path == 'available_phone_numbers':
            return {'data': [{'phone_number': n, 'phone_number_type': 'local', 'features': ['voice'],
                              'reservable': self.eligible, 'cost_information': {
                                  'upfront_cost': '2', 'monthly_cost': self.cost, 'currency': 'USD'}}
                             for n in self.numbers]}
        if path == 'number_reservations':
            self.assertEqual(kwargs['params']['filter[customer_reference]'], self.remote['customer_reference'])
            return {'data': [deepcopy(self.remote)], 'meta': {'page_number': 1, 'total_pages': 1, 'total_results': 1}}
        if path == 'number_reservations/reserved-12':
            return {'data': deepcopy(self.remote)}
        if path == 'balance':
            return {'data': {'available_credit': '55', 'currency': 'USD'}}
        if path == 'regulatory_requirements':
            return {'data': []}
        self.fail('Unexpected GET ' + path)

    @staticmethod
    def until(minutes):
        return (fields.Datetime.now() + timedelta(minutes=minutes)).isoformat() + 'Z'

    def stage(self, order, extend=False):
        reviewed = order.with_context(reservation_token=order.reservation_token)
        if extend:
            reviewed.action_extend_reservation()
        else:
            reviewed.action_reserve_numbers()

    def send(self, order):
        # Simulate the single post-commit callback inside TransactionCase.
        order._send_reservation(order._reservation_signature())

    def hold(self):
        self.stage(self.offer)
        self.assertFalse(self.requests)
        self.send(self.offer)
        return self.offer

    def test_only_eligible_exact_quote_can_be_reserved(self):
        self.eligible = False
        self.assertFalse(self.settings.telnyx_catalog_search('US', 'local', reservable=True))
        params = self.api.call_args.kwargs['params']
        self.assertEqual(params['filter[reservable]'], 'true')
        self.assertEqual(params['filter[exclude_held_numbers]'], 'true')
        with self.assertRaises(UserError):
            self.stage(self.offer)
        self.eligible = True
        self.cost = '2.001'
        self.stage(self.offer)
        self.assertEqual(self.offer.state, 'changed')
        self.assertFalse(self.offer.reservation_ref or self.requests)

    def test_independent_authorization_and_stale_review(self):
        order = self.offer
        with self.assertRaises(AccessError):
            order.with_user(self.user).action_reserve_numbers()
        with self.assertRaises(UserError):
            order.action_reserve_numbers()
        with self.assertRaises(AccessError):
            order.write({'reservation_sid': 'fake'})
        self.settings.set_param('telnyx_allow_reservations', False)
        self.settings.set_param('telnyx_allow_orders', True)
        with self.assertRaises(UserError):
            self.stage(order)
        self.assertFalse(self.requests)
        self.settings.set_param('telnyx_allow_reservations', True)
        stale = order.with_context(reservation_token=order.reservation_token)
        order.action_refresh_quote()
        with self.assertRaises(UserError):
            stale.action_reserve_numbers()

    def test_reserve_and_extend_without_purchase(self):
        order = self.hold()
        self.assertFalse(order.operations_enabled)
        self.assertEqual(order.reservation_state, 'active')
        self.assertEqual(order.reservation_until, min(order.line_ids.mapped('reserved_until')))
        self.assertEqual(order.line_ids.mapped('reserved_phone'), self.numbers)
        self.assertEqual(self.requests, [('number_reservations', {
            'phone_numbers': [{'phone_number': n} for n in self.numbers],
            'customer_reference': order.reservation_ref})])
        self.assertNotEqual(order.reference, order.reservation_ref)
        prior, deadline = order.reservation_until, order.quoted_until
        order.confirmation = order.challenge
        with self.assertRaises(UserError):
            order.action_confirm()
        self.stage(order, extend=True)
        self.send(order)
        self.assertGreater(order.reservation_until, prior)
        self.assertEqual(order.quoted_until, deadline)
        self.assertFalse(order.confirmation)
        self.assertEqual(order.state, 'quoted')
        self.assertEqual(self.requests[-1], ('number_reservations/reserved-12/actions/extend', None))
        ids = order.line_ids.ids
        order.action_refresh_quote()
        self.assertEqual(order.line_ids.ids, ids)
        self.assertEqual(order.line_ids.mapped('reserved_phone'), self.numbers)
        self.assertEqual(self.api.call_args.kwargs['params']['filter[only_reserved_numbers]'], 'true')

    def test_post_error_keeps_both_new_and_extended_reservations_under_review(self):
        def conflicting(method, path, **kwargs):
            result = self.carrier(method, path, **kwargs)
            if method == 'POST':
                result['errors'] = [{'code': 'unconfirmed'}]
            return result

        self.api.side_effect = conflicting
        order = self.hold()
        self.assertEqual(order.reservation_state, 'review')
        self.assertFalse(order.reservation_sid or order.reservation_until)
        order.action_check_reservation()
        self.assertEqual(order.reservation_state, 'active')
        original = order.reservation_until
        self.stage(order, extend=True)
        self.send(order)
        self.assertEqual(order.reservation_state, 'review')
        self.assertEqual(order.reservation_until, original)
        order.action_check_reservation()
        self.assertEqual(order.reservation_state, 'active')
        self.assertGreater(order.reservation_until, original)
        self.assertEqual(len(self.requests), 2)

    def test_recover_lost_create_and_lost_extension_without_reposting(self):
        self.timeout = True
        order = self.hold()
        self.assertEqual(order.reservation_state, 'review')
        self.assertFalse(order.reservation_sid)
        with self.assertRaises(UserError):
            self.stage(order)
        order.action_check_reservation()
        self.assertEqual(order.reservation_state, 'active')
        old = deepcopy(self.remote)
        self.stage(order, extend=True)
        self.send(order)
        new, self.remote = self.remote, old
        with self.assertRaises(UserError):
            order.action_check_reservation()
        with self.assertRaises(UserError):
            self.stage(order, extend=True)
        self.remote = new
        order.action_check_reservation()
        self.assertEqual(order.reservation_state, 'active')
        self.assertEqual(len(self.requests), 2)

    def test_failed_preflight_releases_only_unsent_holds(self):
        order = self.offer
        self.stage(order)
        self.settings.set_param('telnyx_allow_reservations', False)
        self.send(order)
        self.assertFalse(order.reservation_ref or order.reservation_action or order.line_ids.filtered('reserved_phone'))
        self.assertFalse(self.requests)
        self.settings.set_param('telnyx_allow_reservations', True)
        order.action_refresh_quote()
        self.hold()
        self.stage(order, extend=True)
        self.settings.set_param('telnyx_allow_reservations', False)
        self.send(order)
        self.assertFalse(order.reservation_action)
        self.assertEqual(order.reservation_state, 'active')
        self.assertEqual(order.line_ids.mapped('reserved_phone'), self.numbers)
        self.assertEqual(len(self.requests), 1)

    def test_partial_hold_never_becomes_a_purchase(self):
        order = self.hold()
        self.remote['status'] = 'partial_success'
        self.remote['phone_numbers'][1]['status'] = 'failed'
        order.action_check_reservation()
        self.assertEqual(order.reservation_state, 'partial')
        self.assertEqual(order.line_ids.mapped('reservation_status'), ['active', 'failed'])
        self.assertFalse(order.line_ids[1].reserved_phone)
        self.settings.set_param('telnyx_allow_orders', True)
        order.confirmation = order.challenge
        order.action_confirm()
        self.assertEqual(order.state, 'changed')
        self.assertFalse(order._claim())
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(order.line_ids[0].reserved_phone, self.numbers[0])

    def _check_conflicting_reservation_before_purchase(self, nested, row_error=None):
        order = self.hold()
        self.settings.set_param('telnyx_allow_orders', True)
        order.confirmation = order.challenge
        order.action_confirm()
        self.assertTrue(order._claim())

        def conflicting(method, path, **kwargs):
            result = self.carrier(method, path, **kwargs)
            if path == 'number_reservations/reserved-12':
                if row_error:
                    result['data']['phone_numbers'][0][row_error] = 'unconfirmed'
                else:
                    target = result['data'] if nested else result
                    target['errors'] = [{'code': 'stale'}]
            return result

        self.api.side_effect = conflicting
        order._send_claimed()
        self.assertEqual(order.state, 'changed')
        self.assertEqual([path for path, _payload in self.requests], ['number_reservations'])

    def test_reservation_envelope_error_stops_purchase(self):
        self._check_conflicting_reservation_before_purchase(False)

    def test_reservation_resource_error_stops_purchase(self):
        self._check_conflicting_reservation_before_purchase(True)

    def test_single_number_error_stops_purchase(self):
        self._check_conflicting_reservation_before_purchase(True, 'error')

    def test_single_number_errors_stop_purchase(self):
        self._check_conflicting_reservation_before_purchase(True, 'errors')

    def test_quote_expires_during_final_reservation_read(self):
        order = self.hold()
        self.settings.set_param('telnyx_allow_orders', True)
        order.confirmation = order.challenge
        order.action_confirm()
        self.assertTrue(order._claim())
        read = order._read_reservation

        def delayed(settings):
            result = read(settings)
            order._change(quoted_until=fields.Datetime.now())
            return result

        with patch.object(type(order), '_read_reservation', side_effect=delayed):
            order._send_claimed()
        self.assertEqual(order.state, 'changed')
        self.assertEqual(len(self.requests), 1)

    def test_recheck_expiry_even_after_purchase_claim(self):
        order = self.hold()
        self.settings.set_param('telnyx_allow_orders', True)
        order.confirmation = order.challenge
        order.action_confirm()
        self.assertEqual(order.state, 'confirmed')
        self.assertTrue(order._claim())
        self.remote['phone_numbers'][0]['expired_at'] = self.until(-1)
        order._send_claimed()
        self.assertEqual(order.state, 'changed')
        self.assertEqual(len(self.requests), 1)
        order.action_check_reservation()
        self.assertEqual(order.reservation_state, 'expired')

    def test_active_hold_survives_local_cancel_but_expires(self):
        order = self.hold()
        other = self.cart()
        order.action_cancel()
        with self.assertRaises(UserError):
            self.stage(other)
        for row in self.remote['phone_numbers']:
            row['expired_at'] = self.until(-2)
        order.action_check_reservation()
        self.assertFalse(order.line_ids.filtered('reserved_phone'))
        self.stage(other)
        self.assertTrue(other.reservation_ref)
        self.assertEqual(len(self.requests), 1)

    def test_exact_identity_duplicate_and_datetime_checks(self):
        order = self.hold()
        for change in ({'customer_reference': 'mismatch'}, {'id': 'another'},
                       {'phone_numbers': self.remote['phone_numbers'][:1] * 2},
                       {'phone_numbers': self.remote['phone_numbers'][:1]},
                       {'phone_numbers': [dict(item, expired_at='2026-03-04T12:01:00')
                                          for item in self.remote['phone_numbers']]}):
            with self.assertRaises(UserError):
                order._reservation_receipt(dict(self.remote, **change))
        data = deepcopy(self.remote)
        data['phone_numbers'][0]['status'] = 'pending'
        info = receipt(data, order.reservation_ref, order.reservation_sid, self.numbers)
        self.assertEqual(outcome(info, fields.Datetime.now())[0], 'pending')
        self.remote['customer_reference'] = 'mismatch'
        self.assertFalse(order._check_held(self.settings))
