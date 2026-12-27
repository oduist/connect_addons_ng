from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged
from odoo.addons.connect import compat

from ..models.number_lifecycle import CALLER, DID
from ..models.number_order import ORDER
from ..models.queue_agent import SIGNED_DOMAIN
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
        self.profiles = [{'id': sid} for sid in ('our-profile', 'assistant-profile', 'updated-elsewhere')]
        self.inventory = [self.remote]
        self.messaging = []
        self.deleted = []
        self.updated = []
        self.details = {}
        self.reads = []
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
            if path == 'phone_numbers/messaging':
                return {'data': self.messaging, 'meta': {
                    'page_number': 1, 'total_pages': 1, 'total_results': len(self.messaging)}}
            if path == 'messaging_profiles':
                return {'data': self.profiles, 'meta': {
                    'page_number': 1, 'total_pages': 1, 'total_results': len(self.profiles)}}
            if path == 'phone_numbers':
                return {'data': self.inventory, 'meta': {'page_number': 1, 'total_pages': 1, 'total_results': len(self.inventory)}}
            if path in self.details:
                self.reads.append(path)
                return {'data': self.details[path]}
            if path == 'number_orders/child-1':
                return {'data': {'id': 'child-1', 'phone_numbers': [
                    {'id': 'item-1', 'status': 'success', 'phone_number': self.phone}]}}
            self.fail(path)
        if method == 'DELETE':
            self.deleted.append(path)
            if self.lost:
                raise UserError('Carrier timeout')
            return {'data': dict(self.remote, status='deleted'), 'errors': getattr(self, 'release_errors', [])}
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

    def test_number_cannot_route_back_to_its_dispatcher(self):
        for app in (self.number.get_number_app(), self.domain.application):
            with self.assertRaisesRegex(UserError, 'back to the number'):
                self.number.write({'destination': 'texml', 'texml': app.id})

    def test_inbound_pause_and_resume(self):
        app = self.env.ref('connect_telnyx.texml_reject')
        self.number.write({'destination': 'texml', 'texml': app.id})
        with self.assertRaises(AccessError):
            self.number.with_user(self.staff).action_pause_inbound()
        with self.assertRaises(AccessError):
            self.number.write({'inbound_paused': True})
        self.number.action_pause_inbound()
        call = self.env['connect.call'].create({'direction': 'incoming', 'status': 'no-answer', 'telnyx_logged': True})
        self.env['connect.channel'].create({'sid': 'paused-38', 'called': self.phone,
                                            'call': call.id, 'status': 'no-answer'})
        with patch.object(type(app), '_render', return_value='normal route') as render:
            self.assertIn('<Reject', self.did._render_inbound({'To': self.phone, 'CallSid': 'paused-38'}))
            self.assertEqual(call.telnyx_result, 'paused')
            self.assertEqual(call.status, 'no-answer')
            render.assert_not_called()
            self.number.action_resume_inbound()
            self.assertEqual(self.did._render_inbound({'To': self.phone}), 'normal route')
        self.assertEqual(self.number.texml.id, app.id)
        self.assertFalse(self.updated or self.deleted)

    def test_legacy_domain_respects_archived_pause_before_extension(self):
        self.env['connect.telnyx.exten'].create({
            'number': self.phone, 'dst': f'connect.telnyx.texml,{self.domain.application.id}'})
        self.number.action_pause_inbound()
        self.number.active = False
        with patch.object(type(self.env['connect.call']), '_telnyx_route_active', return_value=True), \
                patch.object(type(self.env['connect.telnyx.exten']), '_render', return_value='extension') as render:
            self.assertIn('<Reject', self.domain._route_call({'To': self.phone, 'Called': self.phone}))
            render.assert_not_called()

    def test_dependencies_and_carrier_lock(self):
        with self.assertRaises(UserError):
            self.number.action_review_release()
        self.number.action_pause_inbound()
        self.number.write({'destination': 'texml', 'texml': self.env.ref('connect_telnyx.texml_reject').id})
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

    def _scheduled_sender(self):
        caller = self.env[CALLER].create({
            'friendly_name': 'Former sender', 'number': self.phone, 'sid': 'previous-did', 'is_default': True})
        assistant = self.env['connect.telnyx.ai_assistant'].with_context(skip_telnyx_ai_sync=True).create({
            'name': 'Outreach assistant', 'instructions': 'Confirm the appointment.'})
        return self.env['connect.telnyx.scheduled_call'].create({
            'name': 'Appointment reminder', 'user_id': self.staff.id, 'assistant_id': assistant.id,
            'caller_id': caller.id, 'scheduled_at': fields.Datetime.now() + timedelta(days=2),
            'to_number': '+12025550039'})

    def test_departed_sender_retains_history_without_assignments_on_return(self):
        event = self._scheduled_sender()
        caller = event.caller_id
        employee = self._create_web_phone_user('former_sender', telnyx_outgoing_callerid=caller.id)
        archived = self._create_web_phone_user('former_sender_archived', telnyx_outgoing_callerid=caller.id)
        archived.active = False
        other = self.env['res.company'].create({'name': 'Previous owner'})
        caller.with_company(other).reputation_request = 'b7c1f1c0-7a9d-4f0a-9d3e-2f6a1c4b8e21'
        stale = self.env[CALLER].create({'friendly_name': 'Unused', 'number': '+12025550037', 'sid': 'unused'})
        callers = self.env[CALLER].with_user(self.admin)
        self.inventory = []
        callers.sync()
        callers.sync()
        self.assertFalse(stale.exists())
        self.assertTrue(caller.exists())
        self.assertEqual(event.caller_id, caller)
        self.assertFalse(caller.active or caller.is_default or caller.with_company(other).reputation_request)
        self.assertFalse(employee.telnyx_outgoing_callerid or archived.telnyx_outgoing_callerid)
        self.assertFalse(callers.search([('number', '=', self.phone)]))
        with self.assertRaises(UserError), self.env.cr.savepoint():
            employee.telnyx_outgoing_callerid = caller
        with self.assertRaises(UserError):
            caller.active = True
        replacement = callers.create({'friendly_name': 'New default', 'number': '+12025550036', 'sid': 'other'})
        replacement.with_context(active_test=False).write({'is_default': True})
        self.assertFalse(caller.active or caller.is_default)
        self.inventory = [self.remote, dict(self.remote, id='other', phone_number=replacement.number)]
        callers.sync()
        self.assertTrue(replacement.is_default)
        self.assertEqual(callers.search([('number', '=', self.phone)]).id, caller.id)
        self.assertEqual(caller.sid, self.remote['id'])
        self.assertFalse(caller.is_default or caller.with_context(active_test=False).callerid_users)
        self.assertFalse(caller.with_company(other).reputation_request)
        self.assertEqual(event.caller_id, caller)

    def test_carrier_replaced_between_syncs_retires_assignments(self):
        event = self._scheduled_sender()
        caller = event.caller_id
        employee = self._create_web_phone_user('former_assignment', telnyx_outgoing_callerid=caller.id)
        self.env[CALLER].with_user(self.admin).sync()
        self.assertEqual(event.caller_id, caller)
        self.assertEqual(caller.sid, self.remote['id'])
        self.assertTrue(caller.active)
        self.assertFalse(caller.is_default or employee.telnyx_outgoing_callerid)

    def test_synced_digits_cannot_be_reassigned_by_editing_the_form(self):
        caller = self.env[CALLER].create({
            'friendly_name': 'Desk', 'number': self.phone, 'sid': self.number.sid})
        with self.assertRaises(UserError):
            caller.number = '+12025550039'
        with self.assertRaises(UserError):
            self.number.phone_number = '+12025550039'

    def test_release_removes_manually_created_caller_id(self):
        caller = self.env[CALLER].create({'friendly_name': 'Manual', 'number': self.phone})
        release = self.release()
        self.assertTrue(release._claim())
        release._send_claimed()
        self.assertEqual(release.state, 'succeeded')
        self.assertFalse(caller.exists())

    def test_original_order_cannot_change_another_company_route(self):
        order = self.purchase()
        order.line_ids.action_setup()
        order.line_ids.action_preview()
        other = self.env['res.company'].create({'name': 'New inbound owner'})
        self.number.sudo().write({'routing_company_id': other.id})
        for action in (order.line_ids.action_apply_profile, order.line_ids.action_default_caller):
            with self.assertRaisesRegex(UserError, 'another company'):
                action()
        self.assertFalse(self.updated)

    def test_explicit_caller_selection_reuses_departed_sender(self):
        event = self._scheduled_sender()
        self.inventory = []
        self.env[CALLER].with_user(self.admin).sync()
        self.assertFalse(event.caller_id.active)
        self.inventory = [self.remote]
        order = self.purchase()
        order.line_ids.action_setup()
        order.line_ids.action_default_caller()
        self.assertTrue(event.caller_id.active and event.caller_id.is_default)
        self.assertEqual(event.caller_id.sid, self.remote['id'])

    def test_scheduled_caller_blocks_release_before_delete(self):
        caller = self.env[CALLER].create({
            'friendly_name': 'Scheduled sender', 'number': self.phone, 'sid': self.number.sid})
        order = self.release()
        self.assertTrue(order._claim())
        assistant = self.env['connect.telnyx.ai_assistant'].with_context(skip_telnyx_ai_sync=True).create({
            'name': 'Scheduled assistant', 'instructions': 'Confirm the appointment.'})
        self.env['connect.telnyx.scheduled_call'].create({
            'name': 'Appointment reminder', 'user_id': self.staff.id, 'assistant_id': assistant.id,
            'caller_id': caller.id, 'scheduled_at': fields.Datetime.now() + timedelta(days=2),
            'to_number': '+12025550039'})
        order._send_claimed()
        self.assertFalse(self.deleted)
        self.assertEqual(order.state, 'changed')
        self.assertTrue(caller.exists())
        self.assertTrue(self.number.active)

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
        self.assertFalse(self.did._is_local_destination(self.phone))
        self.assertFalse(purchase.line_ids.reserved_phone)
        self.assertIn('<Reject', self.did._render_inbound({'To': self.phone}))
        with self.assertRaises(UserError):
            self.number.write({'active': True})
        with self.assertRaises(UserError):
            self.number.unlink()
        self.inventory = [{'id': 'did-repurchased', 'phone_number': self.phone, 'customer_reference': 'New'}]
        with patch.object(type(self.s), '_get_telnyx_client'), \
                patch.object(type(self.did), '_update_telnyx_number'):
            self.did.sudo().sync()
        replacement = self.did.search([('phone_number', '=', self.phone)])
        self.assertEqual(replacement.sid, 'did-repurchased')
        self.assertNotEqual(replacement.id, self.number.id)
        self.assertFalse(replacement.inbound_paused)
        self.assertEqual(purchase.line_ids.number_id.id, self.number.id)

    def test_release_waits_for_imported_number_in_partial_purchase(self):
        order = self.orders._new_order('purchase', 'US', 'local', 2, {
            'customer_account': 'org-life', 'line_ids': [
                (0, 0, {'phone': phone, 'reserved_phone': phone})
                for phone in (self.phone, '+12025550039')]})
        result = {'id': 'batch', 'customer_reference': order.reference, 'status': 'pending',
                  'phone_numbers': [{'id': 'item-2', 'phone_number': '+12025550039', 'status': 'success'}]}
        self.assertTrue(order._apply_result(result))
        self.assertEqual(order.state, 'partial')
        self.number.action_pause_inbound()
        with self.assertRaisesRegex(UserError, 'pending number order'):
            self.number.action_review_release()
        self.assertFalse(self.deleted)
        result['phone_numbers'].append({'id': 'item-1', 'phone_number': self.phone, 'status': 'success'})
        self.assertTrue(order._apply_result(dict(result, status='success')))
        release = self.release()
        self.assertTrue(release._claim())
        release._send_claimed()
        first, second = order.line_ids
        self.assertEqual(first.number_id, self.number)
        self.assertFalse(first.reserved_phone)
        self.assertEqual(second.reserved_phone, second.phone)
        self.assertEqual(self.deleted, ['phone_numbers/did-38'])

    def test_release_of_imported_purchase_before_line_setup(self):
        purchase = self.purchase()
        self.assertFalse(purchase.line_ids.number_id)
        release = self.release()
        self.assertTrue(release._claim())
        release._send_claimed()
        self.assertEqual(release.state, 'succeeded')
        self.assertFalse(purchase.line_ids.reserved_phone)
        self.assertEqual(purchase.line_ids.number_id, self.number)
        self.assertTrue(purchase.line_ids.number_id.released_at)
        replacement = self.orders._new_order('purchase', 'US', 'local', 1, {
            'line_ids': [(0, 0, {'phone': self.phone})]})
        replacement._claim_numbers()
        replacement.line_ids.flush(['reserved_phone'])
        self.assertEqual(replacement.line_ids.reserved_phone, self.phone)
        self.assertFalse(replacement.line_ids.number_id)

    def test_release_of_imported_special_before_line_setup(self):
        order, data = self.special(1)
        self.assertTrue(order._apply_result(data))
        order.action_collect_special()
        self.assertEqual(order.line_ids.carrier_status, 'success')
        self.assertFalse(order.line_ids.number_id)
        release = self.release()
        self.assertTrue(release._claim())
        release._send_claimed()
        self.assertEqual(release.state, 'succeeded')
        self.inventory = [dict(self.remote, id='new-did')]
        order.line_ids.action_setup()
        self.assertEqual(order.line_ids.number_id, self.number)
        self.assertTrue(order.line_ids.number_id.released_at)
        self.assertFalse(self.did.search([('phone_number', '=', self.phone)]))

    def _check_conflicting_number_before_release(self, nested):
        order = self.release()
        self.assertTrue(order._claim())

        def conflicting(method, path, **kwargs):
            if method == 'GET' and path == 'phone_numbers/did-38':
                result = {'data': dict(self.remote)}
                target = result['data'] if nested else result
                target['errors'] = [{'code': 'stale'}]
                return result
            return self.carrier(method, path, **kwargs)

        with patch.object(type(self.s), '_telnyx_api_request', side_effect=conflicting):
            order._send_claimed()
        self.assertEqual(order.state, 'changed')
        self.assertTrue(self.number.active)
        self.assertFalse(self.deleted)

    def _assign_messaging(self):
        self.messaging = [dict(self.remote, messaging_profile_id='assistant-profile',
                               features={'mms': {'domestic_two_way': True}})]
        self.profiles[1]['ai_assistant_id'] = 'remote'

    def test_changed_voice_dispatcher_after_claim_blocks_release(self):
        app = self.number.get_number_app().with_context(skip_telnyx_sync=True)
        app.write({'sid': 'number-app'})
        self.remote['connection_id'] = app.sid
        order = self.release()
        self.assertTrue(order._claim())
        app.write({'code_type': 'texml'})
        order._send_claimed()
        self.assertEqual(order.state, 'changed')
        self.assertTrue(self.number.active)
        self.assertFalse(self.deleted)

    def test_messaging_only_assignment_after_claim_blocks_release(self):
        order = self.release()
        self.assertTrue(order._claim())
        self._assign_messaging()
        order._send_claimed()
        self.assertEqual(order.state, 'changed')
        self.assertTrue(self.number.active)
        self.assertFalse(self.deleted)

    def test_messaging_only_assignment_prevents_overwriting_an_assistant(self):
        line = self.purchase().line_ids
        line.action_setup()
        line.action_preview()
        self.assertEqual(line.profile_target, 'our-profile')
        self._assign_messaging()
        with self.assertRaises(UserError):
            line.action_apply_profile()
        line.action_preview()
        self.assertEqual(line.profile_before, 'assistant-profile')
        self.assertFalse(line.profile_target)
        with self.assertRaises(UserError):
            line.action_apply_profile()
        self.assertFalse(self.updated)

    def test_number_envelope_error_stops_release(self):
        self._check_conflicting_number_before_release(False)

    def test_unconfirmed_account_stops_release(self):
        order = self.release()
        self.assertTrue(order._claim())
        reply = {'data': {'organization_id': 'org-life', 'errors': ['unconfirmed']}}
        with patch.object(type(self.s), '_telnyx_api_request', return_value=reply) as api:
            order._send_claimed()
        api.assert_called_once_with('GET', 'whoami', timeout=8)
        self.assertEqual(order.state, 'changed')
        self.assertTrue(self.number.active)

    def test_number_resource_error_stops_release(self):
        self._check_conflicting_number_before_release(True)

    def test_conflicting_release_receipt_needs_reconciliation(self):
        self.release_errors = [{'code': 'rejected'}]
        order = self.release()
        self.assertTrue(order._claim())
        order._send_claimed()
        self.assertEqual(order.state, 'review')
        self.assertTrue(self.number.active)
        self.assertEqual(len(self.deleted), 1)

    def test_lost_release_requires_distinct_checks(self):
        order = self.release()
        self.assertTrue(order._claim())
        self.lost = True
        order._send_claimed()
        order.action_reconcile()
        self.assertEqual(order.state, 'review')
        self.assertTrue(self.number.active)
        self.inventory = [{'id': 'other'}]
        order.action_reconcile()
        self.assertFalse(order.absence_checks)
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

    def test_late_scheduled_caller_does_not_block_a_confirmed_release(self):
        order = self.release()
        self.assertTrue(order._claim())
        self.lost = True
        order._send_claimed()
        self.assertEqual(order.state, 'review')
        event = self._scheduled_sender()
        event.caller_id.write({'is_default': False})
        self.inventory = []
        order.action_reconcile()
        order._change(absence_checked=fields.Datetime.now() - timedelta(minutes=2))
        event.caller_id.flush()
        self.env.cr.execute('UPDATE connect_telnyx_outgoing_callerid SET sid=%s WHERE id=%s',
                            [self.number.sid, event.caller_id.id])
        compat.invalidate_recordset(event.caller_id)
        order.action_reconcile()
        self.assertEqual(order.state, 'succeeded')
        self.assertFalse(self.number.active or event.caller_id.active)

    def test_voice_activation_requires_a_working_destination(self):
        line = self.purchase().line_ids
        line.action_setup()
        self.number.get_number_app().with_context(skip_telnyx_sync=True).write({'sid': 'voice-app'})
        self.remote['connection_id'] = 'previous-app'
        self.number.destination = 'user'
        line.action_preview()
        with self.assertRaisesRegex(UserError, 'inbound destination'):
            line.action_apply_voice()
        employee = self._create_web_phone_user('order_voice')
        self.number.user = employee
        employee.active = False
        with self.assertRaisesRegex(UserError, 'inbound destination'):
            line.action_apply_voice()
        self.assertFalse(self.updated)
        employee.active = True
        line.action_apply_voice()
        self.assertEqual(self.updated, [('phone_numbers/did-38', {'connection_id': 'voice-app'})])

    def test_voice_activation_rechecks_assistant_after_preview(self):
        line = self.purchase().line_ids
        line.action_setup()
        self.number.get_number_app().with_context(skip_telnyx_sync=True).write({'sid': 'voice-app'})
        assistant = self.env['connect.telnyx.ai_assistant'].with_context(skip_telnyx_ai_sync=True).create({
            'name': 'Inbound assistant', 'instructions': 'Help callers.', 'sid': 'assistant-test'})
        self.number.write({'destination': 'ai_assistant', 'ai_assistant': assistant.id})
        line.action_preview()
        assistant.active = False
        with self.assertRaisesRegex(UserError, 'inbound destination'):
            line.action_apply_voice()
        assistant.write({'active': True, 'sid': False})
        with self.assertRaisesRegex(UserError, 'inbound destination'):
            line.action_apply_voice()
        self.assertFalse(self.updated)
        assistant.sid = 'published'
        line.action_apply_voice()
        self.assertEqual(self.updated, [('phone_numbers/did-38', {'connection_id': 'voice-app'})])

    def _check_route_confirmation(self, voice):
        line = self.purchase().line_ids
        line.action_setup()
        if voice:
            self.number.get_number_app().with_context(skip_telnyx_sync=True).write({'sid': 'voice-app'})
            employee = self._create_web_phone_user('route_confirmation')
            self.number.write({'destination': 'user', 'user': employee.id})
        apply_route = line.action_apply_voice if voice else line.action_apply_profile
        line.action_preview()
        for nested in (False, True):
            def conflict(method, path, **kwargs):
                if method != 'PATCH':
                    return self.carrier(method, path, **kwargs)
                result = {'data': {**self.remote, **kwargs['payload']}}
                target = result['data'] if nested else result
                target['errors'] = [{'code': 'route_unconfirmed'}]
                return result

            with patch.object(type(self.s), '_telnyx_api_request', side_effect=conflict):
                with self.assertRaises(UserError):
                    apply_route()
            self.assertTrue(line.preview_at)
            self.assertFalse(line.order_id.event_ids.filtered(lambda e: e.kind == 'route'))
        apply_route()
        self.assertFalse(line.preview_at)
        self.assertEqual(len(line.order_id.event_ids.filtered(lambda e: e.kind == 'route')), 1)

    def test_voice_assignment_needs_error_free_confirmation(self):
        self._check_route_confirmation(True)

    def test_messaging_assignment_needs_error_free_confirmation(self):
        self._check_route_confirmation(False)

    def test_order_setup_checks_remote_assistants_on_both_profiles(self):
        line = self.purchase().line_ids
        line.action_setup()
        self.remote['messaging_profile_id'] = 'assistant-profile'
        for profile in self.profiles[:2]:
            line.action_preview()
            self.assertEqual(line.profile_target, 'our-profile')
            profile['ai_assistant_id'] = 'remote'
            with self.assertRaises(UserError):
                line.action_apply_profile()
            line.action_preview()
            self.assertFalse(line.profile_target)
            profile.pop('ai_assistant_id')
        self.assertFalse(self.updated)

    def test_order_setup_preserves_dedicated_messaging_after_preview(self):
        line = self.purchase().line_ids
        line.action_setup()
        self.remote['messaging_profile_id'] = 'assistant-profile'
        line.action_preview()
        self.assertEqual(line.profile_target, 'our-profile')
        assistant = self.env['connect.telnyx.ai_assistant'].with_context(skip_telnyx_ai_sync=True).create({
            'name': 'Order assistant', 'instructions': 'Help callers.', 'sid': 'assistant-test'})
        self.env['connect.telnyx.ai.messaging'].create({
            'name': 'Support', 'assistant_id': assistant.id, 'profile_sid': 'assistant-profile',
            'mms_number_id': self.number.id, 'vision_confirmed': True})
        with self.assertRaises(UserError):
            line.action_apply_profile()
        line.action_preview()
        self.assertFalse(line.profile_target)
        with self.assertRaises(UserError):
            line.action_apply_profile()
        self.assertFalse(self.updated)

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
        self.assertEqual(order.state, 'submitted')
        self.assertFalse(order.line_ids)
        order.action_collect_special()
        order.action_collect_special()
        self.assertEqual(order.state, 'succeeded')
        self.assertFalse(order.next_check)
        self.assertEqual(order.line_ids.linked_order_id, 'child-1')
        self.assertEqual(order.line_ids.phone, self.phone)
        self.assertEqual(order.event_ids.filtered(lambda e: e.kind == 'reply').note, 'Available')
        order.line_ids.action_setup()
        self.assertEqual(order.line_ids.number_id.id, self.number.id)
        self.assertFalse(self.updated or self.deleted)

    def special(self, quantity=2):
        order = self.orders.browse(self.orders.create_request('US', 'local', quantity)['res_id'])
        order._change(customer_account='org-life', state='submitted')
        return order, {'id': 'adv-1', 'customer_reference': order.reference,
                       'status': 'ordered', 'orders': ['child-%s' % (i + 1) for i in range(quantity)]}

    def child(self, index, state, **values):
        ref = 'child-%s' % index
        line = {'id': 'item-%s' % index, 'phone_number': '+120255500%02d' % (37 + index),
                'status': state, **values}
        self.details['number_orders/' + ref] = {
            'id': ref, 'phone_numbers_count': 1, 'phone_numbers': [line], 'status': state}
        return line

    def test_linked_order_errors_keep_successful_line_under_review(self):
        order, data = self.special(quantity=1)
        self.assertTrue(order._apply_result(data))
        self.child(1, 'success')
        for nested in (False, True):
            def conflict(method, path, **kwargs):
                result = self.carrier(method, path, **kwargs)
                if path == 'number_orders/child-1':
                    result = {'data': dict(result['data'])}
                    target = result['data'] if nested else result
                    target['errors'] = [{'code': 'unconfirmed'}]
                return result

            with patch.object(type(self.s), '_telnyx_api_request', side_effect=conflict):
                order.action_collect_special()
            self.assertEqual(order.state, 'review')
            self.assertFalse(order.line_ids)
        order.action_collect_special()
        self.assertEqual(order.state, 'succeeded')
        self.assertEqual(order.line_ids.phone, self.phone)

    def test_inventory_hold_exception_and_failure(self):
        order, data = self.special()
        self.assertTrue(order._apply_result(dict(data, status='hold', orders=[])))
        self.assertEqual(order.state, 'submitted')
        self.assertGreater(order.next_check, fields.Datetime.now() + timedelta(hours=5))
        self.details['advanced_orders/adv-1'] = dict(data, status='exception', orders=[], comments='Check address')
        order.action_reconcile()
        order.action_reconcile()
        self.assertEqual(order.carrier_status, 'exception')
        self.assertEqual(order.event_ids.filtered(lambda e: e.kind == 'reply').note, 'Check address')
        self.assertEqual(order.event_ids.mapped('kind').count('exception'), 1)
        self.details['advanced_orders/adv-1']['status'] = 'failed'
        order.action_reconcile()
        self.assertEqual(order.state, 'failed')
        self.assertFalse(order.next_check or order.line_ids or self.updated or self.deleted)

    def test_bounded_checks_resume_reads_only(self):
        order, data = self.special()
        self.assertTrue(order._apply_result(data))
        self.child(1, 'success')
        self.child(2, 'pending')
        order._change(checks=71)
        order.action_collect_special()
        self.assertEqual(order.checks, 72)
        self.assertTrue(order.checks_paused)
        with self.assertRaises(AccessError):
            order.with_user(self.staff).action_resume_checks()
        order.action_resume_checks()
        self.assertEqual(order.checks, 0)
        self.assertFalse(order.checks_paused)
        self.assertLessEqual(order.next_check, fields.Datetime.now())
        with self.assertRaises(UserError):
            order.action_resume_checks()
        self.child(2, 'success')
        order.action_collect_special()
        self.assertEqual(order.state, 'succeeded')
        self.assertFalse(order.next_check or order.checks_paused or self.updated or self.deleted)

    def test_partial_delivery_and_signed_child_notification(self):
        order, data = self.special()
        self.assertTrue(order._apply_result(data))
        self.child(1, 'success')
        self.child(2, 'pending', requirements_met=False, requirements_status='requirement-info-pending')
        order.action_reconcile()
        self.assertEqual(order.state, 'partial')
        self.assertEqual(order.child_progress['child-2']['state'], 'requirements')
        self.assertTrue(order.next_check)
        fulfilled, pending = order.line_ids
        with self.assertRaises(UserError):
            pending.action_setup()
        fulfilled.action_setup()
        self.assertEqual(fulfilled.number_id, self.number)
        service = self.orders.with_user(self.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)
        event = {'data': {'id': 'child-event', 'event_type': 'number_order.complete',
                          'payload': {'id': 'another-order', 'status': 'success'}}}
        service._on_order_notification(event)
        self.assertNotIn('callback', order.event_ids.mapped('kind'))
        event['data']['payload']['id'] = 'child-2'
        self.orders._on_order_notification(event)
        self.assertNotIn('callback', order.event_ids.mapped('kind'))
        service._on_order_notification(event)
        service._on_order_notification(event)
        self.assertEqual(order.event_ids.mapped('kind').count('callback'), 1)
        self.assertEqual(order.checks, 0)
        self.assertLessEqual(order.next_check, fields.Datetime.now())
        self.assertEqual(pending.carrier_status, 'pending')
        self.child(2, 'failure')
        order.action_reconcile()
        self.assertEqual(order.state, 'partial')
        self.assertEqual(pending.carrier_status, 'failure')
        self.assertEqual(fulfilled.number_id, self.number)
        self.assertFalse(order.next_check or self.updated or self.deleted)
        event['data']['id'] = 'late-child-event'
        service._on_order_notification(event)
        self.assertFalse(order.next_check)
        self.assertEqual(order.event_ids.mapped('kind').count('callback'), 1)
        self.assertEqual(self.reads, ['number_orders/child-1', 'number_orders/child-2', 'number_orders/child-2'])

    def test_batches_are_fair_and_only_successful_lines_complete(self):
        order, data = self.special(6)
        self.assertTrue(order._apply_result(data))
        for i in range(1, 7):
            self.child(i, 'pending', requirements_met=False)
        order.action_reconcile()
        self.assertEqual(order.state, 'requirements')
        self.assertEqual(len(order.line_ids), 4)
        self.assertEqual(len(self.reads), 4)
        for i in range(1, 7):
            self.child(i, 'success')
        order.action_reconcile()
        self.assertEqual(len(self.reads), 8)
        self.assertEqual(self.reads[4:6], ['number_orders/child-5', 'number_orders/child-6'])
        self.assertEqual(order.state, 'partial')
        order.action_reconcile()
        self.assertEqual(order.state, 'succeeded')
        self.assertEqual(len(order.line_ids), 6)
        self.assertEqual(len(self.reads), 10)
        self.assertFalse(order.next_check)

    def test_delayed_child_list_remains_open(self):
        order, data = self.special()
        self.assertTrue(order._apply_result(dict(data, orders=[])))
        self.assertEqual(order.state, 'submitted')
        self.assertTrue(order.next_check)
        self.details['advanced_orders/adv-1'] = dict(data, orders=['child-1'])
        order.action_reconcile()
        order.action_reconcile()
        self.assertEqual(order.state, 'partial')
        self.assertTrue(order.next_check)
        self.details['advanced_orders/adv-1'] = data
        self.child(2, 'success')
        order.action_reconcile()
        self.assertEqual(order.state, 'succeeded')
        self.assertFalse(order.next_check)

    def test_pending_documents_do_not_hide_late_delivery(self):
        order, data = self.special()
        self.assertTrue(order._apply_result(dict(data, orders=['child-1'])))
        self.child(1, 'pending', requirements_met=False)
        order.action_reconcile()
        self.assertEqual(order.state, 'requirements')
        self.details['advanced_orders/adv-1'] = data
        self.child(2, 'success')
        order.action_reconcile()
        self.assertEqual(order.state, 'partial')
        self.assertEqual(order.line_ids.mapped('carrier_status'), ['pending', 'success'])
        self.assertEqual(order.child_progress['child-1']['state'], 'requirements')
        self.assertTrue(order.next_check)
        self.child(1, 'success')
        order.action_reconcile()
        self.assertEqual(order.state, 'succeeded')
        self.assertFalse(order.next_check or self.updated or self.deleted)

    def test_failed_first_child_does_not_hide_late_delivery(self):
        order, data = self.special()
        self.assertTrue(order._apply_result(dict(data, orders=['child-1'])))
        self.child(1, 'failure')
        order.action_reconcile()
        self.assertEqual(order.state, 'submitted')
        self.assertTrue(order.next_check)
        self.details['advanced_orders/adv-1'] = data
        self.child(2, 'success')
        order.action_reconcile()
        self.assertEqual(order.state, 'partial')
        self.assertEqual(set(order.line_ids.mapped('carrier_status')), {'failure', 'success'})
        self.assertFalse(order.next_check)

    def test_cancelled_child_settles_only_its_own_number(self):
        order, data = self.special()
        self.assertTrue(order._apply_result(data))
        self.child(1, 'cancelled')
        self.child(2, 'success')
        order.action_reconcile()
        self.assertEqual(order.state, 'partial')
        self.assertEqual(set(order.line_ids.mapped('carrier_status')), {'failure', 'success'})
        self.assertFalse(order.next_check)

    def test_invalid_or_reassigned_lines_do_not_replace_known_results(self):
        order, data = self.special()
        for refs in (['child-1'] * 2, ['adv-1'], ['../child-1'], ['a', 'b', 'c'], False, [{}]):
            self.assertFalse(order._apply_result(dict(data, orders=refs)))
        self.assertFalse(order._apply_result(dict(data, country_code='PL')))
        self.assertFalse(order.child_refs)
        self.assertTrue(order._apply_result(data))
        self.child(1, 'pending')
        self.child(2, 'pending')
        order.action_reconcile()
        self.assertEqual(order.state, 'submitted')
        one, two = order.line_ids
        self.child(1, 'success')
        other = self.details['number_orders/child-2']
        row = other['phone_numbers'][0]
        for invalid in [None, dict(other, id='unknown'), dict(other, phone_numbers_count=2),
                        dict(other, phone_numbers=[], phone_numbers_count=0),
                        *[dict(other, phone_numbers=[item]) for item in (
                            None, dict(row, country_iso_alpha2='PL'), dict(row, phone_number=1),
                            dict(row, id=one.carrier_id), dict(row, id='replacement'),
                            dict(row, phone_number=one.phone), dict(row, status='unknown'))]]:
            self.details['number_orders/child-2'] = invalid
            order.action_reconcile()
            self.assertEqual(order.state, 'review')
            self.assertEqual(one.carrier_status, 'pending')
            self.assertEqual(two.carrier_id, 'item-2')
            self.assertEqual(len(order.line_ids), 2)
        self.child(2, 'success')
        order.action_reconcile()
        self.assertEqual(order.state, 'succeeded')
        self.assertFalse(self.updated or self.deleted)
