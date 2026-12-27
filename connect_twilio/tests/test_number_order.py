from odoo.addons.connect import compat
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged

from .common import TwilioTestCommon
from .number_http import ADDRESS, BUNDLE, IDENTITY, NUMBER, PHONE, NumberHTTP
from ..models.catalog import CALLER, NUMBER as PBX_NUMBER
from ..models.number_address import label as address_label
from ..models.number_inventory import moment
from ..models.number_inventory import TYPES
from ..models.number_order import ORDER
from ..models.twilio_api import TwilioTransport


@tagged('at_install', '-post_install')
class TestNumberOrder(TwilioTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.account = 'AC' + uuid4().hex
        cls.settings = cls.env['connect.settings'].search([], limit=1)
        cls.settings.write(dict(account_sid=cls.account, auth_token=uuid4().hex, twilio_region='us1'))
        cls.reviewer = new_test_user(cls.env, login='number-reviewer', groups='base.group_user,connect.group_admin')
        cls.operator = new_test_user(cls.env, login='number-operator', groups='base.group_user,connect.group_user')

    def setUp(self):
        super().setUp()
        self.api = NumberHTTP(self.account)
        self.startPatcher(patch.object(TwilioTransport, 'request', side_effect=self.api))

    def _order(self, op='buy', **values):
        inputs = dict(operation=op, phone=PHONE, country_id=self.env.ref('base.us').id, reference='Office move 86',
                      acknowledge=True, number_sid=NUMBER if op != 'buy' else False)
        return self.env[ORDER].with_user(self.reviewer).create(dict(inputs, **values))

    def _review(self, order):
        order.action_review()
        return order.with_context(twilio_review_revision=order.review_revision)

    def _queue(self, order):
        self.settings.write(dict(twilio_buy_numbers=True, twilio_release_numbers=True))
        self._review(order).action_confirm()
        self.assertEqual(order.state, 'queued')
        self.assertTrue(order.reservation)
        return order

    def _dispatch(self, order):
        # The production callback commits the transition in a separate cursor.
        self.assertTrue(order._start())
        self.assertFalse(order._start())
        order._send()

    def test_operator_and_webhook_have_no_access(self):
        order = self._order()
        for user in (self.operator, self.env.ref('connect.user_connect_webhook')):
            for right in ('read', 'write', 'create', 'unlink'):
                with self.assertRaises(AccessError):
                    compat.check_access(self.env[ORDER].with_user(user), right)
            for name in ('countries', 'lookup', 'search', 'review', 'confirm', 'cancel', 'reconcile', 'link_draft'):
                with self.assertRaises(AccessError):
                    getattr(order.with_user(user), 'action_' + name)()
        with self.assertRaises(AccessError):
            order.write(dict(reservation='manual'))
        with self.assertRaises(AccessError):
            self.env[ORDER].with_context(default_review_revision='fake').create({})
        self.assertFalse(self.api.calls)

    def test_country_and_inventory_by_type_and_basic_lookup(self):
        order = self._order(area_code='202', need_voice=True, need_sms=True, contains='55')
        order.action_countries()
        self.assertIn('United States', order.results)
        for kind in TYPES:
            order.number_type = kind
            order.action_search()
            self.assertIn(PHONE, order.results)
            self.assertIn('VOICE / SMS', order.results)
            self.assertEqual(self.api.calls[-1][2]['Contains'], '55')
        self.assertEqual(len([c for c in self.api.calls if '/AvailablePhoneNumbers/US/' in c[1]]), 7)
        order.action_lookup()
        self.assertIn('not found', order.results)
        self.assertNotIn('Fields', self.api.calls[-2][2])
        self.api.lookup = {'valid': False}
        order.action_lookup()
        self.assertIn('invalid number', order.results)
        self.api.available.update(beta=True)
        order.action_search()
        self.assertNotIn(PHONE, order.results)
        order.include_beta = True
        order.action_search()
        self.assertIn('beta', order.results)

    def test_no_blind_purchase_missing_or_changed_price(self):
        order = self._order()
        self.api.rate = None
        with self.assertRaises(ValidationError):
            order.action_review()
        self.api.rate = '0.90'
        reviewed = self._review(order)
        self.assertIn('0.90 USD per month', reviewed.review_preview)
        with self.assertRaises(UserError):
            reviewed.action_confirm()
        self.settings.twilio_buy_numbers = True
        self.api.rate = '1.20'
        with self.assertRaises(UserError):
            reviewed.action_confirm()
        self.api.available.update(phone_number='+12025550199')
        with self.assertRaises(ValidationError):
            order.action_review()
        self.assertFalse(self.api.changes)

    def test_exact_purchase_and_separate_local_import(self):
        self.api.available['address_requirements'] = 'local'
        order = self._order(address_sid=ADDRESS, bundle_sid=BUNDLE, identity_sid=IDENTITY)
        self._queue(order)
        self.assertFalse(self.api.changes)
        self._dispatch(order)
        self.assertEqual(order.state, 'done', order.result)
        self.assertEqual(order.receipt_sid, NUMBER)
        self.assertEqual(self.api.changes[0][2], dict(PhoneNumber=PHONE, FriendlyName=PHONE, AddressSid=ADDRESS,
                                                       BundleSid=BUNDLE, IdentitySid=IDENTITY))
        self.assertFalse(self.env[PBX_NUMBER].search_count([('phone_number', '=', PHONE)]))
        context = order.action_link_draft()['context']
        local = self.env[ORDER].with_user(self.reviewer).with_context(**context).create(dict(reference='PBX import'))
        self._review(local).action_confirm()
        self.assertEqual(local.state, 'done')
        self.assertEqual(self.env[PBX_NUMBER].search([('phone_number', '=', PHONE)]).sid, NUMBER)
        self.assertEqual(self.env[CALLER].search([('number', '=', PHONE)]).sid, NUMBER)
        self.assertEqual(len(self.api.changes), 1)
        with self.assertRaises(UserError):
            order.action_confirm()

    def test_market_bound_address_bundle_and_account(self):
        order = self._order()
        self.api.available.update(address_requirements='local')
        self.assertTrue(self._review(order).blocked)
        self.api.address.update(iso_country='CA')
        order.address_sid = ADDRESS
        with self.assertRaises(ValidationError):
            order.action_review()
        self.api.address.update(iso_country='US', account_sid='AC' + uuid4().hex)
        with self.assertRaises(UserError):
            order.action_review()
        self.api.address.update(account_sid=self.account)
        order.bundle_sid = BUNDLE
        self.api.rule.update(iso_country='AU')
        with self.assertRaises(ValidationError):
            order.action_review()
        self.api.rule.update(iso_country='US')
        self.api.bundle.update(status='draft')
        with self.assertRaises(ValidationError):
            order.action_review()
        self.assertFalse(self.api.changes)

    def test_duplicate_order_cannot_replay_after_timeout(self):
        first, second = self._order(), self._order()
        self._queue(first)
        with self.assertRaises(UserError):
            self._queue(second)
        with self.assertRaises(UserError):
            first.unlink()
        self.api.timeout = True
        self._dispatch(first)
        self.assertEqual(first.state, 'uncertain')
        self.assertNotIn('sensitive', first.result)
        self.assertTrue(first.reservation)
        self.assertFalse(first._start())
        with self.assertRaises(UserError):
            first.action_cancel()
        first.action_reconcile()
        self.assertEqual(first.state, 'done')
        self.assertFalse(first.reservation)
        with self.assertRaises(UserError):
            second.action_review()
        self.assertEqual(len(self.api.changes), 1)

    def test_disabled_reviewer_cannot_dispatch_approved_purchase(self):
        order = self._queue(self._order())
        self.reviewer.active = False
        self._dispatch(order)
        self.assertEqual(order.state, 'stopped')
        self.assertFalse(self.api.changes)

    def test_cancel_switch_and_expiring_review(self):
        order = self._queue(self._order())
        order.action_cancel()
        self.assertFalse(order._start())
        other = self._queue(self._order())
        self.settings.twilio_buy_numbers = False
        self._dispatch(other)
        self.assertEqual(other.state, 'stopped')
        third = self._queue(self._order())
        third._save(dict(review_checked=fields.Datetime.now() - timedelta(minutes=16)))
        self._dispatch(third)
        self.assertEqual(third.state, 'stopped')
        last = self._queue(self._order())
        self.settings.account_sid = 'AC' + uuid4().hex
        self.assertFalse(self.settings.twilio_buy_numbers or self.settings.twilio_release_numbers)
        self._dispatch(last)
        self.assertEqual(last.state, 'stopped')
        self.assertFalse(self.api.changes)

    def test_local_import_preserves_existing_routing_and_rejects_mismatch(self):
        self.api.seed()
        order = self._order('link')
        number = self.env[PBX_NUMBER].create(dict(phone_number=PHONE, friendly_name='Office', destination='user',
                                                   sid='PN' + uuid4().hex))
        self.assertTrue(self._review(order).blocked)
        number.sid = NUMBER
        self._review(order).action_confirm()
        self.assertEqual((number.friendly_name, number.destination), ('Office', 'user'))
        self.assertFalse(self.api.changes)

    def test_linked_number_keeps_its_phone_number(self):
        number = self.env[PBX_NUMBER].create(dict(phone_number=PHONE, sid=NUMBER))
        with self.assertRaises(ValidationError):
            number.phone_number = '+12025550199'
        number.write(dict(phone_number=PHONE, friendly_name='Office'))
        self.assertEqual(number.friendly_name, 'Office')

    def test_submission_keeps_the_reviewed_companies(self):
        company = self.env['res.company'].create({'name': 'Second office'})
        self.reviewer.company_ids += company
        self.settings.twilio_buy_numbers = True
        order = self._order().with_context(allowed_company_ids=[company.id])
        with patch('odoo.addons.connect_twilio.models.number_order.dispatch') as worker:
            self._review(order).action_confirm()
            self.env.cr.postcommit.run()
        self.assertEqual(worker.call_args.args[-1], {'allowed_company_ids': [company.id]})

    def test_long_address_label_explains_its_limit(self):
        with self.assertRaisesRegex(ValidationError, 'label'):
            address_label(self._order(label='A' * 64))

    def test_provider_timestamps_are_read_on_every_python(self):
        for text, expected in (('2099-01-05T10:00:00.1Z', '2099-01-05T10:00:00.100000+00:00'),
                               ('2099-01-05T10:00:00.1234567Z', '2099-01-05T10:00:00.123456+00:00'),
                               ('2099-01-05T10:00:00-0530', '2099-01-05T10:00:00-05:30')):
            with self.subTest(text=text):
                self.assertEqual(moment(text).isoformat(), expected)
        with self.assertRaises(UserError):
            moment('soon')

    def test_invalid_form_text_is_not_reported_as_provider_data(self):
        with self.assertRaisesRegex(ValidationError, 'printable characters'):
            self._order(reference='R' * 256).action_review()

    def test_release_checks_local_and_provider_dependencies(self):
        self.api.seed(trunk_sid='TK' + uuid4().hex, emergency_status='Active',
                      sms_url='https://owner.example.org/hidden?token=sensitive')
        order = self._order('release')
        self.api.add_service()
        self.api.addons = [dict(sid='XE' + uuid4().hex, account_sid=self.account, resource_sid=NUMBER)]
        self.api.senders = [dict(sid='XE' + uuid4().hex, sender_id='whatsapp:' + PHONE)]
        self.env[PBX_NUMBER].create(dict(phone_number=PHONE))
        rec = self._review(order)
        self.assertTrue(rec.blocked)
        for reason in ('trunk', 'Emergency', 'Custom sms', 'Messaging Service', 'Assigned add-on',
                       'WhatsApp sender', 'Connect number'):
            self.assertIn(reason, rec.review_preview)
        self.assertNotIn('sensitive', rec.review_preview)
        with self.assertRaises(UserError):
            rec.action_confirm()
        self.api.failed_page = True
        with self.assertRaises(UserError):
            order.action_review()
        self.assertFalse(self.api.changes)

    def test_late_service_membership_prevents_release(self):
        self.api.seed()
        order = self._queue(self._order('release'))
        self.api.add_service()
        self._dispatch(order)
        self.assertFalse(self.api.changes)
        self.assertEqual(order.state, 'stopped')

    def test_release_lost_response_reconciles_using_both_reads(self):
        self.api.seed()
        order = self._queue(self._order('release'))
        self.api.timeout = True
        self._dispatch(order)
        self.assertEqual(order.state, 'uncertain')
        self.api.lost_get = True
        with self.assertRaises(UserError):
            order.action_reconcile()
        self.api.lost_get = False
        order.action_reconcile()
        self.assertEqual(order.state, 'done')
        self.assertEqual(len(self.api.changes), 1)

    def test_immediate_rejection_closes_the_order_with_its_code(self):
        order = self._queue(self._order())
        self.api.reject = (400, 21631)
        self._dispatch(order)
        self.assertEqual(order.state, 'closed')
        self.assertIn('21631', order.result)
        self.assertNotIn('sensitive', order.result)
        self.assertFalse(order.reservation or order.receipt_sid or order.closed_by)
        self.api.reject = (503, 20503)
        second = self._queue(self._order())
        self._dispatch(second)
        self.assertEqual(second.state, 'uncertain')
        self.assertTrue(second.reservation)

    def test_provider_rejection_needs_a_case_and_unchanged_inventory(self):
        order = self._queue(self._order())
        self.api.timeout = True
        self._dispatch(order)
        with self.assertRaises(UserError):
            order.action_close_rejected()
        order.case_reference = 'Support 9988'
        case = order.with_context(twilio_case_reference=order.case_reference)
        with self.assertRaises(UserError):
            case.action_close_rejected()
        self.assertTrue(order.reservation)
        self.api.owned = {}
        case.action_close_rejected()
        self.assertEqual(order.state, 'closed')
        self.assertEqual(order.closed_by, self.reviewer)
        self.assertFalse(order.reservation)
        self.assertEqual(len(self.api.changes), 1)
        with self.assertRaises(AccessError):
            order.case_reference = 'Edited'

    def test_typed_and_standard_provisioning(self):
        for kind in ('mobile', 'toll_free', 'national'):
            self.api.kind = kind.replace('_', ' ')
            self.api.owned = {}
            order = self._queue(self._order(number_type=kind))
            self._dispatch(order)
            self.assertEqual(order.state, 'done')
            if kind != 'national':
                remove = self._queue(self._order('release', number_type=kind))
                self._dispatch(remove)
                self.assertEqual(remove.state, 'done')
        self.assertEqual(len(self.api.changes), 5)
