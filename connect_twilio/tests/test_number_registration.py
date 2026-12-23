from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged

from .common import TwilioTestCommon, response
from .number_http import ADDRESS, BUNDLE, NUMBER, REGULATION, NumberHTTP
from ..models.number_order import ORDER
from ..models.twilio_api import TwilioTransport


EVALUATION = 'EL' + '8' * 32
USER = 'OY' + '7' * 32
DOCUMENT = 'OY' + '2' * 32


class RegistrationHTTP(NumberHTTP):
    def __init__(self, account):
        super().__init__(account)
        self.book, self.used = [], []
        self.pending = self.bad_receipt = False
        self.rule['requirements'] = dict(
            end_user=[dict(name='Company', fields=['business_name', 'registration_number'])],
            supporting_document=[[dict(name='Address', accepted_documents=[
                dict(name='Proof of local address', fields=['address_sids'])])]])
        self.item = dict(sid='BV' + '3' * 32, bundle_sid=BUNDLE, object_sid='RD' + '8' * 32, account_sid=account)
        self.evaluation = dict(sid=EVALUATION, account_sid=account, regulation_sid=REGULATION, bundle_sid=BUNDLE,
                               status='noncompliant', results=[dict(error_code=22214, failure_reason='PRIVATE',
                                                                   invalid=[dict(error_code=22215)])])
        self.bundle.update(status='draft', email='PRIVATE', friendly_name='PRIVATE')

    def address_record(self):
        self.book = [dict(self.address, verified=True, customer_name='PRIVATE', city='PRIVATE', emergency_enabled=False,
                          street='PRIVATE', region='NY', postal_code='10001', friendly_name='Old label')]
        return self.book[0]

    def _regulatory(self, route):
        if route == 'Regulations':
            return response({'results': [self.rule]})
        if route == 'Regulations/' + REGULATION:
            return response(self.rule)
        if route == 'Bundles':
            return response({'results': [self.bundle]})
        if route == 'Bundles/' + BUNDLE:
            return response(self.bundle)
        if route == 'Bundles/' + BUNDLE + '/ItemAssignments':
            return response({'results': [self.item]})
        if route == 'Bundles/' + BUNDLE + '/Evaluations':
            return response({'results': [self.evaluation]})
        if route == 'Bundles/%s/Evaluations/%s' % (BUNDLE, EVALUATION):
            return response(self.evaluation)
        for key, path, sid, name in (('end_user_types', 'EndUserTypes', USER, 'business'),
                                     ('supporting_document_types', 'SupportingDocumentTypes', DOCUMENT, 'passport')):
            row = dict(sid=sid, friendly_name=name.title(), machine_name=name,
                       fields=[dict(machine_name='last_name', friendly_name='Surname')])
            if route == path:
                return response({key: [row]})
            if route == path + '/' + sid:
                return response(row)
        raise AssertionError(route)

    def __call__(self, method, url, **kwargs):
        path = urlsplit(url).path
        data = (kwargs.get('params') if method == 'GET' else kwargs.get('data')) or {}
        if path.startswith('/v2/RegulatoryCompliance/'):
            self.calls.append((method, path, data))
            assert method == 'GET'
            return self._regulatory(path.split('/RegulatoryCompliance/')[-1])
        if not path.startswith(self.prefix + 'Addresses'):
            return super().__call__(method, url, **kwargs)
        self.calls.append((method, path, data))
        route = path[len(self.prefix):-5]
        if route == 'Addresses/' + ADDRESS + '/DependentPhoneNumbers':
            return response({'dependent_phone_numbers': self.used})
        if route == 'Addresses' and method == 'GET':
            rows = [r for r in self.book if 'FriendlyName' not in data or data['FriendlyName'] == r['friendly_name']]
            return response({'addresses': rows})
        if route not in ('Addresses', 'Addresses/' + ADDRESS):
            raise AssertionError(route)
        if method == 'GET':
            return response(self.book[0]) if self.book else response({'code': 20404, 'message': 'PRIVATE'}, 404)
        if not self.pending:
            if method == 'DELETE':
                self.book = []
            else:
                if route == 'Addresses':
                    self.address_record()
                for key, value in {'CustomerName': 'customer_name', 'Street': 'street', 'StreetSecondary': 'street_secondary',
                                   'City': 'city', 'Region': 'region', 'PostalCode': 'postal_code',
                                   'IsoCountry': 'iso_country', 'FriendlyName': 'friendly_name'}.items():
                    if key in data:
                        self.book[0][value] = data[key]
        if self.timeout:
            raise TimeoutError('PRIVATE')
        if method == 'DELETE':
            return response(None, 204)
        result = self.book[0].copy()
        if self.bad_receipt:
            result['account_sid'] = 'AC' + 'f' * 32
        return response(result, 201 if route == 'Addresses' else 200)


@tagged('at_install', '-post_install')
class TestNumberRegistration(TwilioTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.account = 'AC' + uuid4().hex
        cls.settings = cls.env['connect.settings'].search([], limit=1)
        cls.settings.write(dict(account_sid=cls.account, auth_token=uuid4().hex, twilio_region='us1'))
        cls.admin = new_test_user(cls.env, login='address-admin', groups='base.group_user,connect.group_admin')
        cls.operator = new_test_user(cls.env, login='address-operator', groups='base.group_user,connect.group_user')
        cls.us = cls.env.ref('base.us')
        cls.contact = cls.env['res.partner'].create(dict(
            name='PRIVATE Office', street='PRIVATE Street', street2='Suite 201', city='New York', zip='10001',
            country_id=cls.us.id, state_id=cls.env['res.country.state'].search([('country_id', '=', cls.us.id), ('code', '=', 'NY')], limit=1).id))

    def setUp(self):
        super().setUp()
        self.api = RegistrationHTTP(self.account)
        self.startPatcher(patch.object(TwilioTransport, 'request', side_effect=self.api))

    def _order(self, op='buy', **values):
        vals = dict(country_id=self.us.id, operation=op, reference='Office move', acknowledge=True)
        if op in ('address_update', 'address_create'):
            vals['address_contact_id'] = self.contact.id
        if op in ('address_update', 'address_delete'):
            vals['address_sid'] = ADDRESS
        return self.env[ORDER].with_user(self.admin).create(dict(vals, **values))

    def _review(self, order):
        order.action_review()
        return order.with_context(twilio_review_revision=order.review_revision)

    def _run(self, order):
        self.settings.twilio_manage_addresses = True
        self._review(order).action_confirm()
        self.assertTrue(order._start())
        order._send()
        return order

    def test_registration_directory_and_redacted_detail(self):
        order = self._order(end_user_type='business', bundle_sid=BUNDLE)
        order.action_registration()
        self.assertIn('registration_number', order.results)
        self.assertIn('Proof of local address', order.results)
        self.assertIn(BUNDLE, order.results)
        self.assertEqual(self.api.calls[0][2]['EndUserType'], 'business')
        self.assertEqual(self.api.calls[0][2]['IncludeConstraints'], 'true')
        order.action_registration_bundle()
        self.assertIn(self.api.item['object_sid'], order.results)
        self.assertIn(EVALUATION, order.results)
        self.assertIn('22214, 22215', order.results)
        self.assertNotIn('PRIVATE', order.results)
        order.evaluation_sid = EVALUATION
        self.assertFalse(order.results)
        order.action_registration_bundle()
        self.assertIn('noncompliant', order.results)
        self.assertFalse(self.api.changes)

    def test_details_must_match_parent_and_account(self):
        order = self._order(bundle_sid=BUNDLE, end_user_type='individual')
        for action in (order.action_registration_bundle, order.action_registration):
            with self.assertRaises(UserError):
                action()
        order.end_user_type = False
        self.api.evaluation.update(bundle_sid='BU' + '1' * 32)
        with self.assertRaises(UserError):
            order.action_registration_bundle()
        self.api.bundle['account_sid'] = 'AC' + '3' * 32
        with self.assertRaises(UserError):
            order.action_registration()
        self.assertFalse(order.results)

    def test_registration_types(self):
        order = self._order()
        for action, sid in ((order.action_end_user_types, USER), (order.action_document_types, DOCUMENT)):
            action()
            self.assertIn(sid, order.results)
            order.requirement_type_sid = sid
            action()
            self.assertIn('last_name', order.results)
            order.requirement_type_sid = False

    def test_address_permissions(self):
        order = self._order('address_create')
        for name in ('addresses', 'registration', 'end_user_types', 'document_types', 'registration_bundle'):
            with self.assertRaises(AccessError):
                getattr(order.with_user(self.operator), 'action_' + name)()
        self.assertFalse(self.api.calls)
        with self.assertRaises(AccessError):
            order.write(dict(request_target='fake'))
        with self.assertRaises(UserError):
            self._review(order).action_confirm()
        self.settings.twilio_manage_addresses = True
        self.settings.account_sid = 'AC' + 'd' * 32
        self.assertFalse(self.settings.twilio_manage_addresses)
        with self.assertRaises(UserError):
            order.action_review()
        self.assertFalse(self.api.changes)

    def test_create_and_lost_response(self):
        self.api.timeout = True
        order = self._run(self._order('address_create'))
        self.assertEqual(order.state, 'uncertain')
        payload = self.api.changes[0][2]
        self.assertEqual(payload['StreetSecondary'], 'Suite 201')
        self.assertEqual(payload['EmergencyEnabled'], 'false')
        self.assertEqual(payload['AutoCorrectAddress'], 'false')
        self.assertNotIn('PRIVATE', order.review_preview)
        self.contact.street = 'Contact changed after dispatch'
        order.action_reconcile()
        self.assertEqual(order.receipt_sid, ADDRESS)
        self.assertFalse(order.reservation)
        self.assertNotIn('PRIVATE', order.result)
        self.assertFalse(order._start())
        self.assertEqual(len(self.api.changes), 1)

    def test_create_duplicate_and_update(self):
        order = self._run(self._order('address_create', label='New York'))
        self.assertEqual(order.state, 'done')
        order = self._review(self._order('address_create'))
        self.assertTrue(order.blocked)
        self.contact.street = 'New Street'
        order = self._run(self._order('address_update'))
        self.assertEqual(order.state, 'done')
        self.assertEqual(self.api.book[0]['street'], self.contact.street)
        self.assertNotIn('IsoCountry', self.api.changes[-1][2])
        self.assertNotIn('EmergencyEnabled', self.api.changes[-1][2])

    def test_prior_user_change_or_country_mismatch_blocks(self):
        self.settings.twilio_manage_addresses = True
        order = self._review(self._order('address_create'))
        self.contact.street = 'Changed Street'
        with self.assertRaises(UserError):
            order.action_confirm()
        order.country_id = self.env.ref('base.ca')
        with self.assertRaises(UserError):
            order.action_review()
        self.assertFalse(self.api.changes)

    def test_emergency_and_dependencies(self):
        row = self.api.address_record()
        row['emergency_enabled'] = True
        order = self._review(self._order('address_delete'))
        self.assertTrue(order.blocked)
        row['emergency_enabled'] = False
        self.api.used = [dict(sid=NUMBER, account_sid=self.account)]
        order.action_addresses()
        self.assertIn(NUMBER, order.results)
        self.assertNotIn('PRIVATE', order.results)
        order.action_review()
        self.assertTrue(order.blocked)
        self.api.used = []
        self.settings.twilio_manage_addresses = True
        order = self._review(order)
        self.assertFalse(order.blocked)
        self.api.used = [dict(sid=NUMBER, account_sid=self.account)]
        with self.assertRaises(UserError):
            order.action_confirm()
        self.assertFalse(self.api.changes)

    def test_remove_and_check_account_absence(self):
        self.api.address_record()
        order = self._run(self._order('address_delete'))
        self.assertEqual(order.state, 'done')
        self.assertEqual(order.receipt_sid, ADDRESS)
        self.assertFalse(self.api.book)

    def test_unconfirmed_keeps_reservation_and_protects_number_order(self):
        self.api.address_record()
        self.api.timeout = self.api.pending = True
        order = self._run(self._order('address_update'))
        self.assertEqual(order.state, 'uncertain')
        self.assertTrue(order.reservation)
        purchase = self._order(phone=self.api.phone, address_sid=ADDRESS)
        purchase.action_review()
        self.assertTrue(purchase.blocked)
        with self.assertRaises(UserError):
            order.action_reconcile()
        order.case_reference = 'Case 01'
        order.with_context(twilio_case_reference=order.case_reference).action_close_rejected()
        self.assertEqual(order.state, 'closed')
        self.assertFalse(order.reservation)

    def test_foreign_receipt_requires_manual_check(self):
        self.api.bad_receipt = True
        order = self._run(self._order('address_create'))
        self.assertEqual(order.state, 'uncertain')
        self.assertFalse(order.receipt_sid)
        self.api.book[0]['account_sid'] = 'AC' + '3' * 32
        with self.assertRaises(UserError):
            order.action_reconcile()
        self.assertTrue(order.reservation)
