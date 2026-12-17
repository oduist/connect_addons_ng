from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch, Mock

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged

from ..models.number_lifecycle import CALLER, DID
from ..models.number_order import ORDER
from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestNumberLifecycle(TelnyxTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.s = cls.env['connect.settings'].sudo()
        cls.s.set_param('telnyx_account_sid', 'org-life')
        cls.s.set_param('telnyx_allow_orders', True)
        cls.s.set_param('telnyx_messaging_profile_id', 'our-profile')
        cls.admin = new_test_user(cls.env, login='did_lifecycle', groups='base.group_user,connect.group_admin')
        cls.staff = new_test_user(cls.env, login='did_staff', groups='base.group_user,connect.group_user')
        cls.did = cls.env[DID].with_user(cls.admin)
        cls.phone = '+12025550038'
        cls.number = cls.did.create({'phone_number': cls.phone, 'sid': 'did-38'})
        cls.orders = cls.env[ORDER].with_user(cls.admin)

    def setUp(self):
        super().setUp()
        self.remote = {'id': 'did-38', 'phone_number': self.phone, 'status': 'active',
                       'country_iso_alpha2': 'US', 'phone_number_type': 'local', 'deletion_lock_enabled': False}
        self.inventory = [self.remote]
        self.deleted = []
        self.updated = []
        self.lost = False
        mock = patch.object(type(self.s), '_telnyx_api_request', side_effect=self.carrier)
        mock.start()
        self.addCleanup(mock.stop)

    def carrier(self, method, path, payload=None, params=None, **kw):
        if method == 'GET':
            if path == 'whoami':
                return {'data': {'organization_id': 'org-life'}}
            if path == 'phone_numbers/did-38':
                return {'data': self.remote}
            if path == 'phone_numbers':
                return {'data': self.inventory, 'meta': {'total_pages': 1, 'total_results': len(self.inventory)}}
            if path == 'number_orders/child-1':
                return {'data': {'id': 'child-1', 'phone_numbers': [
                    {'id': 'item-1', 'status': 'success', 'phone_number': self.phone}]}}
            self.fail(path)
        if method == 'DELETE':
            self.deleted.append(path)
            if self.lost:
                raise UserError('Carrier timeout')
            return {'data': dict(self.remote, status='deleted')}
        if method == 'PATCH':
            self.updated.append((path, payload))
            self.remote.update(payload)
            return {'data': self.remote}
        self.fail(method)

    def release(self):
        self.number.action_pause_inbound()
        action = self.number.action_review_release()
        order = self.orders.browse(action['res_id'])
        self.assertIn(self.phone, order.challenge)
        order.confirmation = order.challenge
        order.action_confirm()
        return order

    def purchase(self):
        o = self.orders._new_order('purchase', 'US', 'local', 1, {
            'line_ids': [(0, 0, {'phone': self.phone, 'carrier_status': 'success',
                                 'reserved_phone': self.phone})]})
        o._change(customer_account='org-life', state='succeeded')
        return o

    def test_inbound_pause_and_resume(self):
        self.number.write({'destination': 'texml', 'texml': self.domain.application.id})
        with self.assertRaises(AccessError):
            self.number.with_user(self.staff).action_pause_inbound()
        with self.assertRaises(AccessError):
            self.number.write({'inbound_paused': True})
        self.number.action_pause_inbound()
        call = self.env['connect.call'].create({'direction': 'incoming', 'status': 'no-answer', 'telnyx_logged': True})
        self.env['connect.channel'].create({'sid': 'paused-38', 'called': self.phone,
                                            'call': call.id, 'status': 'no-answer'})
        with patch.object(type(self.env['oduist.license']), 'check_license', return_value=True), \
                patch.object(type(self.domain.application), 'render', return_value='normal route') as render:
            self.assertIn('<Reject', self.did.render_inbound({'To': self.phone, 'CallSid': 'paused-38'}))
            self.assertEqual(call.telnyx_result, 'paused')
            self.assertEqual(call.status, 'no-answer')
            render.assert_not_called()
            self.number.action_resume_inbound()
            self.assertEqual(self.did.render_inbound({'To': self.phone}), 'normal route')
        self.assertEqual(self.number.texml.id, self.domain.application.id)
        self.assertFalse(self.updated or self.deleted)

    def test_dependencies_and_carrier_lock(self):
        with self.assertRaises(UserError):
            self.number.action_review_release()
        self.number.action_pause_inbound()
        self.number.write({'destination': 'texml', 'texml': self.domain.application.id})
        with self.assertRaisesRegex(UserError, 'routing'):
            self.number.action_review_release()
        self.number.write({'destination': False})
        for key in ('deletion_lock_enabled', 'emergency_enabled', 'messaging_profile_id',
                    'call_forwarding_enabled', 'connection_id'):
            self.remote[key] = True
            with self.assertRaises(UserError):
                self.number.action_review_release()
            self.remote[key] = False
        cid = self.env[CALLER].create({'friendly_name': 'Test', 'number': self.phone, 'is_default': True})
        with self.assertRaisesRegex(UserError, 'caller ID'):
            self.number.action_review_release()
        cid.is_default = False
        self.env['connect.channel'].create({'sid': 'active-life', 'called': self.phone, 'status': 'ringing'})
        with self.assertRaisesRegex(UserError, 'active calls'):
            self.number.action_review_release()
        self.assertFalse(self.deleted)

    def test_disabling_or_changing_a_release(self):
        order = self.release()
        with self.assertRaises(UserError):
            self.number.action_resume_inbound()
        with self.assertRaises(UserError):
            self.number.write({'phone_number': '+12025550039'})
        self.remote['deletion_lock_enabled'] = True
        self.assertFalse(order._claim())
        self.assertEqual(order.state, 'changed')
        order.action_cancel()
        self.number.action_resume_inbound()
        self.assertFalse(self.deleted)

    def test_release_archive_and_repurchase_with_new_id(self):
        purchase = self.purchase()
        purchase.line_ids.action_setup()
        self.assertEqual(purchase.line_ids.number_id.routing_company_id, purchase.company_id)
        order = self.release()
        self.assertTrue(order._claim())
        order._send_claimed()
        order._send_claimed()
        self.assertEqual(self.deleted, ['phone_numbers/did-38'])
        self.assertEqual(order.state, 'succeeded')
        self.assertFalse(self.number.active)
        self.assertTrue(self.number.released_at)
        self.assertFalse(purchase.line_ids.reserved_phone)
        self.assertIn('<Reject', self.did.render_inbound({'To': self.phone}))
        with self.assertRaises(UserError):
            self.number.write({'active': True})
        with self.assertRaises(UserError):
            self.number.unlink()
        returned = SimpleNamespace(id='did-repurchased', phone_number=self.phone, customer_reference='New')
        client = Mock()
        client.phone_numbers.list.return_value = [returned]
        with patch.object(type(self.s), 'get_telnyx_client', return_value=client), \
                patch.object(type(self.did), 'update_telnyx_number'):
            self.did.sudo().sync()
        replacement = self.did.search([('phone_number', '=', self.phone)])
        self.assertEqual(replacement.sid, 'did-repurchased')
        self.assertNotEqual(replacement.id, self.number.id)
        self.assertFalse(replacement.inbound_paused)
        self.assertEqual(purchase.line_ids.number_id.id, self.number.id)

    def test_lost_release_requires_distinct_checks(self):
        order = self.release()
        self.assertTrue(order._claim())
        self.lost = True
        order._send_claimed()
        order.action_reconcile()
        self.assertEqual(order.state, 'review')
        self.assertTrue(self.number.active)
        self.inventory = []
        order.action_reconcile()
        order.action_reconcile()
        self.assertEqual(order.absence_checks, 1)
        self.assertTrue(self.number.active)
        order._change(absence_checked=fields.Datetime.now() - timedelta(minutes=2))
        order.action_reconcile()
        self.assertEqual(order.state, 'succeeded')
        self.assertFalse(self.number.active)
        self.assertEqual(len(self.deleted), 1)

    def test_assignment_ignored_number_and_changed_preview(self):
        order = self.purchase()
        self.number.is_ignored = True
        with self.assertRaises(UserError):
            order.line_ids.action_setup()
        self.number.is_ignored = False
        order.line_ids.action_setup()
        self.assertEqual(order.line_ids.number_id, self.number)
        self.assertFalse(self.updated)
        order.line_ids.action_default_caller()
        self.assertTrue(self.env[CALLER].search([('number', '=', self.phone)]).is_default)
        order.line_ids.action_preview()
        self.remote['messaging_profile_id'] = 'updated-elsewhere'
        with self.assertRaises(UserError):
            order.line_ids.action_apply_profile()
        self.assertFalse(self.updated)
        order.line_ids.action_preview()
        order.line_ids.action_apply_profile()
        self.assertEqual(self.updated, [('phone_numbers/did-38/messaging', {'messaging_profile_id': 'our-profile'})])
        self.assertFalse(order.line_ids.preview_at)

    def test_special_order_correspondence_and_activation(self):
        action = self.orders.create_request('US', 'local', 1)
        order = self.orders.browse(action['res_id'])
        order._change(customer_account='org-life', state='submitted')
        order.case_note = 'Awaiting availability'
        order.action_add_note()
        data = {'id': 'adv-1', 'customer_reference': order.reference,
                'status': 'ordered', 'orders': ['child-1'], 'comments': 'Available'}
        self.assertTrue(order._apply_result(data))
        order.action_collect_special()
        order.action_collect_special()
        self.assertEqual(order.line_ids.phone, self.phone)
        self.assertEqual(order.event_ids.filtered(lambda e: e.kind == 'reply').note, 'Available')
        order.line_ids.action_setup()
        self.assertEqual(order.line_ids.number_id.id, self.number.id)
        self.assertFalse(self.updated or self.deleted)
