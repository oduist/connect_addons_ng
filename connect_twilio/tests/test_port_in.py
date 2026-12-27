from odoo.addons.connect import compat
from datetime import datetime, timedelta, timezone
import re
from unittest.mock import patch
from uuid import uuid4

from odoo.exceptions import AccessError, UserError
from odoo.tests import HttpCase, tagged

from .common import TwilioTestCommon
from .port_http import KW, OTHER, PORT, PU, PortHTTP, setup_transfer, timestamp
from ..models import number_order
from ..models.number_inventory import moment
from ..models.number_order import ORDER
from ..models.twilio_api import TwilioTransport


@tagged('at_install', '-post_install')
class TestPortIn(TwilioTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.account = 'AC' + uuid4().hex
        cls.settings = cls.env['connect.settings'].search([], limit=1)
        cls.settings.write(dict(account_sid=cls.account, auth_token=uuid4().hex, twilio_region='us1'))
        cls.admin, cls.agent, cls.values = setup_transfer(cls.env)

    def setUp(self):
        super().setUp()
        self.api = PortHTTP(self.account)
        self.startPatcher(patch.object(TwilioTransport, 'request', side_effect=self.api))
        self.settings.write(dict(twilio_porting=True, twilio_manage_porting=True))

    def _order(self, **kw):
        return self.env[ORDER].with_user(self.admin).create(dict(self.values, **kw))

    def _review(self, order):
        order.action_review()
        return order.with_context(twilio_review_revision=order.review_revision)

    def _submit(self, order, pin=''):
        self._review(order)._confirm_port('carrier-private', pin)
        self.assertTrue(order._start())
        order._send(('carrier-private', pin))
        return order

    def _cancel(self, action):
        order = self._review(self._order(operation=action, port_request_sid=KW, port_phone_sid=PU))
        order.action_confirm()
        self.assertTrue(order._start())
        order._send()
        return order

    def test_controls_access_and_reset(self):
        order = self._order()
        for name in ('portability', 'port_directory', 'port_inspect'):
            with self.assertRaises(AccessError):
                getattr(order.with_user(self.agent), 'action_' + name)()
        self.settings.twilio_porting = False
        self.assertFalse(self.settings.twilio_manage_porting)
        with self.assertRaises(UserError):
            order.action_portability()
        self.assertFalse(self.api.calls)
        self.settings.twilio_porting = True
        order = self._review(order)
        with self.assertRaises(UserError):
            order._confirm_port('carrier-private', '')
        self.settings.twilio_manage_porting = True
        self.settings.twilio_region = 'ie1'
        self.assertFalse(self.settings.twilio_porting or self.settings.twilio_manage_porting)

    def test_bounded_porting_directory_and_detail(self):
        self.api.present = self.api.second = True
        order = self._order(operation='port_remove', port_request_sid=KW, phone=False)
        order.action_port_directory()
        self.assertIn(KW, order.results)
        self.assertIn(OTHER, order.results)
        self.assertNotIn('PRIVATE', order.results)
        self.assertEqual(self.api.calls[-1][2], {'Size': 50, 'Token': OTHER})
        order.action_port_inspect()
        self.assertIn(PU, order.results)
        self.assertNotIn(self.api.phone, order.results)
        order.phone = self.api.phone
        order.action_port_inspect()
        self.assertIn(self.api.phone, order.results)
        self.assertNotIn('814950', order.results)
        self.api.loop = True
        with self.assertRaises(UserError):
            order.action_port_directory()

    def test_portability_and_prerequisites(self):
        order = self._order()
        order.action_portability()
        self.assertIn('portable', order.results)
        self.assertEqual(self.api.calls[-1][2]['TargetAccountSid'], self.account)
        self.api.check.update(account_sid='AC' + '1' * 32)
        with self.assertRaises(UserError):
            order.action_portability()
        self.api.check.update(account_sid=None, portable=False, not_portable_reason_code=22132)
        order.action_review()
        self.assertIn('22132', order.review_preview)
        self.assertTrue(order.blocked)
        for changes in (dict(port_target=datetime.now(timezone.utc).date()), dict(number_type='toll_free'),
                        dict(port_bill_sid='none'), dict(country_id=self.env.ref('base.ca').id)):
            with self.assertRaises(UserError):
                self._order(**changes).action_review()
        self.assertFalse(self.api.changes)

    def test_approval_is_bound_to_signer_and_account(self):
        order = self._review(self._order())
        with self.assertRaises(UserError):
            order.action_confirm()
        with self.assertRaises(UserError):
            order._confirm_port('', '')
        self.env['res.partner'].browse(order.port_signer_id.id).email = 'other@example.org'
        with self.assertRaises(UserError):
            order._confirm_port('carrier-private', '')
        self.assertFalse(self.api.changes)

    def test_mobile_requires_pin_and_never_stores_it(self):
        self.api.check.update(number_type='MOBILE')
        self.api.child.update(phone_number_type='MOBILE')
        self.api.kind = 'mobile'
        order = self._review(self._order(number_type='mobile'))
        self.assertTrue(order.port_pin_required)
        with self.assertRaises(UserError):
            order._confirm_port('carrier-private', '')
        self._submit(order, '087623')
        self.assertEqual(order.state, 'tracking')
        self.assertEqual(order.receipt_sid, KW)
        self.assertEqual(order.port_phone_sid, PU)
        self.assertEqual(self.api.changes[0][2]['phone_numbers'][0]['pin'], '087623')
        body = self.api.changes[0][2]['losing_carrier_information']
        self.assertEqual(body['account_number'], 'carrier-private')
        self.assertEqual(body['address']['state'], 'NY')
        self.assertEqual(body['authorized_representative_email'], 'authorized@example.org')
        stored = str(order.read()[0])
        for value in ('087623', '814950', 'carrier-private', 'PRIVATE', 'authorized@example.org'):
            self.assertNotIn(value, stored)

    def test_one_port_pending_until_final_ownership(self):
        order = self._submit(self._order(port_target=datetime.now(timezone.utc).date() + timedelta(days=14)))
        self.assertEqual(order.state, 'tracking')
        self.assertIn('target_port_in_date', self.api.changes[0][2])
        self.assertNotIn('pin', self.api.changes[0][2]['phone_numbers'][0])
        self.assertTrue(order.reservation)
        with self.assertRaises(UserError):
            self._review(self._order())._confirm_port('another', '')
        with self.assertRaises(UserError):
            order.unlink()
        self.api.child.update(port_in_phone_number_status='Port Pending')
        order.action_reconcile()
        self.assertEqual(order.port_status, 'port_pending')
        self.api.child.update(port_in_phone_number_status='Completed')
        self.api.transfer['port_in_request_status'] = 'Completed'
        with self.assertRaises(UserError):
            order.action_reconcile()
        self.api.seed()
        order.action_reconcile()
        self.assertEqual(order.state, 'done')
        self.assertFalse(order.reservation)
        self.assertEqual(len(self.api.changes), 1)
        self.assertFalse(order._start())

    def test_lost_receipt_can_only_recover_matching_bill_number_account_and_time(self):
        self.api.timeout = True
        order = self._submit(self._order())
        self.assertEqual(order.state, 'uncertain')
        self.assertFalse(order.receipt_sid)
        with self.assertRaises(UserError):
            order.action_reconcile()
        order.port_recovery_sid = KW
        for changes in (dict(documents=[]), dict(date_created=timestamp(-1)), dict(account_sid='AC' + '8' * 32)):
            original = self.api.transfer.copy()
            self.api.transfer.update(changes)
            with self.assertRaises(UserError):
                order.action_reconcile()
            self.api.transfer = original
        self.api.child.update(phone_number='+12025550183')
        with self.assertRaises(UserError):
            order.action_reconcile()
        self.api.child.update(phone_number=self.api.phone)
        order.action_reconcile()
        self.assertEqual(order.state, 'tracking')
        self.assertEqual(len(self.api.changes), 1)

    def test_group_port_cannot_cancel_others(self):
        self.api.transfer['phone_numbers'].append(dict(phone_number='+12025550133', port_in_phone_number_sid='PU' + 'c' * 32))
        whole = self._review(self._order(operation='port_cancel', port_request_sid=KW))
        self.assertTrue(whole.blocked)
        with self.assertRaises(UserError):
            whole.action_confirm()
        order = self._cancel('port_remove')
        self.assertEqual(order.state, 'tracking')
        self.assertEqual(self.api.changes[0][1], PORT + '/' + KW + '/PhoneNumber/' + PU)
        self.api.child.update(port_in_phone_number_status='Canceled')
        order.action_reconcile()
        self.assertFalse(order.reservation)
        self.assertEqual(order.port_status, 'canceled')
        self.assertEqual(len(self.api.changes), 1)

    def test_completed_transfer_can_overtake_a_cancellation(self):
        order = self._cancel('port_cancel')
        self.api.child.update(port_in_phone_number_status='Completed')
        self.api.transfer['port_in_request_status'] = 'Completed'
        with self.assertRaises(UserError):
            order.action_reconcile()
        self.api.seed()
        order.action_reconcile()
        self.assertEqual(order.state, 'closed')
        self.assertFalse(order.reservation)
        self.assertIn('did not stop', order.result)

    def test_canceled_transfer_is_not_a_confirmed_transfer(self):
        order = self._submit(self._order())
        self.api.child.update(port_in_phone_number_status='Canceled')
        self.api.transfer['port_in_request_status'] = 'Canceled'
        order.action_reconcile()
        self.assertEqual(order.state, 'closed')
        self.assertEqual(order.port_status, 'canceled')
        self.assertFalse(order.reservation)

    def test_expired_request_with_a_canceled_number_ends_the_cancellation(self):
        order = self._cancel('port_cancel')
        self.api.child.update(port_in_phone_number_status='Canceled')
        self.api.transfer['port_in_request_status'] = 'Expired'
        order.action_reconcile()
        self.assertEqual((order.state, order.port_status), ('done', 'canceled'))
        self.assertFalse(order.reservation)

    def test_expired_request_is_closed_and_does_not_block_the_directory(self):
        order = self._submit(self._order())
        self.api.transfer['port_in_request_status'] = 'Expired'
        order.action_reconcile()
        self.assertEqual((order.state, order.port_status), ('closed', 'expired'))
        self.assertFalse(order.reservation)
        cancel = self._review(self._order(operation='port_cancel', port_request_sid=KW))
        self.assertTrue(cancel.blocked)
        self.api.directory_status = 'Expired'
        cancel.action_port_directory()
        self.assertIn('expired', cancel.results)

    def test_transfer_is_tracked_before_portability_is_evaluated(self):
        self.api.child.update(phone_number_type=None, country=None)
        order = self._submit(self._order())
        self.assertEqual((order.state, order.receipt_sid), ('tracking', KW))
        self.api.child.update(phone_number_type='unknown', portable=False, not_portability_reason_code=22130)
        order.action_reconcile()
        self.assertIn('22130', order.result)
        self.api.child['phone_number_type'] = 'MOBILE'
        with self.assertRaises(UserError):
            order.action_reconcile()

    def test_unknown_status_stays_open_and_blocks_cancellation(self):
        order = self._submit(self._order())
        self.api.child['port_in_phone_number_status'] = 'Carrier Review'
        self.api.directory_status = 'Carrier Review'
        order.action_reconcile()
        self.assertEqual((order.state, order.port_status), ('tracking', 'carrier_review'))
        cancel = self._review(self._order(operation='port_cancel', port_request_sid=KW))
        self.assertTrue(cancel.blocked)
        cancel.action_port_directory()
        self.assertIn('carrier_review', cancel.results)

    def test_number_that_cannot_be_ported_is_reported(self):
        order = self._order()
        for changes in (dict(country='CA'),
                        dict(portable=False, country=None, number_type=None, pin_and_account_number_required=None)):
            self.api.check.update(changes)
            order.action_portability()
            self.assertIn('unavailable for port-in', order.results)
            order.action_review()
            self.assertTrue(order.blocked)

    def test_canceled_request_ends_a_number_with_a_stale_status(self):
        order = self._submit(self._order())
        self.api.transfer['port_in_request_status'] = 'Canceled'
        order.action_reconcile()
        self.assertEqual((order.state, order.port_status), ('closed', 'canceled'))

    def test_fractional_and_unreadable_timestamps_keep_the_receipt(self):
        self.api.transfer['date_created'] = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.123Z')
        self.api.child['port_date'] = '2099-01-05T10:00:00.000Z'
        order = self._submit(self._order())
        self.assertEqual(order.state, 'tracking')
        self.assertIn('2099-01-05', order.result)
        order._save(dict(state='submitted', receipt_sid=False, port_phone_sid=False))
        self.api.child['port_date'] = 'soon'
        with patch.object(number_order.PortPlan, 'submit', return_value=KW), \
                patch.object(type(order), '_approved', lambda rec: number_order.PortPlan(rec._inventory())):
            order._send(('carrier-private', ''))
        self.assertEqual((order.state, order.receipt_sid), ('uncertain', KW))
        for fraction, micros in (('1', 100000), ('123', 123000), ('1234567', 123456)):
            self.assertEqual(moment('2026-01-05T10:00:00.%sZ' % fraction),
                             datetime(2026, 1, 5, 10, 0, 0, micros, tzinfo=timezone.utc))

    def test_later_transfer_does_not_block_closing_a_lost_one(self):
        self.api.timeout = True
        order = self._submit(self._order())
        order.case_reference = 'Support 7781'
        case = order.with_context(twilio_case_reference=order.case_reference)
        with self.assertRaises(UserError):
            case.action_close_rejected()
        later = self._order(phone='+12025550188')
        later._save(dict(state='tracking', receipt_sid=KW, submitted=order.submitted + timedelta(minutes=1)))
        case.action_close_rejected()
        self.assertEqual(order.state, 'closed')

    def test_whole_request_cancel_and_deadline(self):
        self.api.child.update(port_date=timestamp(1))
        order = self._review(self._order(operation='port_cancel', port_request_sid=KW))
        self.assertTrue(order.blocked)
        self.assertIn('72 hours', order.review_preview)
        self.api.child.update(port_date=timestamp(7))
        order = self._cancel('port_cancel')
        self.assertEqual(order.state, 'tracking')
        self.assertEqual(self.api.changes[0][:2], ('DELETE', PORT + '/' + KW))
        self.api.child.update(port_in_phone_number_status='Canceled')
        self.api.transfer.update(port_in_request_status='Canceled')
        order.action_reconcile()
        self.assertEqual(order.state, 'done')

    def test_lost_credentials_or_changed_permission_stops_before_post(self):
        order = self._review(self._order())
        order._confirm_port('private', '')
        self.assertTrue(order._start())
        order._send()
        self.assertEqual(order.state, 'stopped')
        other = self._review(self._order())
        other._confirm_port('private', '')
        self.settings.twilio_manage_porting = False
        self.assertTrue(other._start())
        other._send(('private', ''))
        self.assertEqual(other.state, 'stopped')
        self.assertFalse(self.api.changes)


@tagged('post_install', '-at_install')
class TestPortPost(HttpCase):
    def _token(self, user):
        self.authenticate(user.login, 'local')
        page = self.url_open('/web')
        return re.search(r"""csrf_token["']?\s*:\s*["']([^"'\s]+)""", page.text)[1]

    def test_http_authorization_csrf_and_single_acceptance(self):
        account = 'AC' + uuid4().hex
        cfg = self.env['connect.settings'].search([], limit=1)
        cfg.write(dict(account_sid=account, auth_token=uuid4().hex, twilio_region='us1'))
        cfg.write(dict(twilio_porting=True, twilio_manage_porting=True))
        admin, agent, values = setup_transfer(self.env)
        order = self.env[ORDER].with_user(admin).create(values)
        url = '/twilio/number/order/%d/port' % order.id
        api = PortHTTP(account)
        # HttpCase may execute post-commit hooks before returning the HTTP response.
        # Keep the queue boundary observable and run the worker in its own tests.
        with patch.object(TwilioTransport, 'request', side_effect=api), patch.object(number_order, 'dispatch') as worker:
            order.action_review()
            body = dict(revision=order.review_revision, carrier='private', pin='', authorize='yes')
            self.assertEqual(self.url_open(url, data=dict(body, csrf_token=self._token(agent))).status_code, 403)
            token = self._token(admin)
            self.assertEqual(self.url_open(url, data=body).status_code, 400)
            body['csrf_token'] = token
            self.assertEqual(self.url_open(url, data=dict(body, authorize='no')).status_code, 400)
            self.assertEqual(self.url_open(url, data=dict(body, revision='old')).status_code, 409)
            result = self.url_open(url, data=body)
            self.assertEqual(result.status_code, 202)
            self.assertEqual(result.text, 'Queued')
            self.assertEqual(self.url_open(url, data=body).status_code, 409)
            self.assertFalse(api.changes)
            self.assertLessEqual(worker.call_count, 1)
            compat.invalidate_recordset(order)
            self.assertEqual(order.state, 'queued')
