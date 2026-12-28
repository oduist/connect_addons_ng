from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from ..models.inventory import BINDING, reset_unreviewed_sync
from ..models.reputation import INTERNAL
from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxInventory(TelnyxTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('telnyx_account_sid', 'org-inventory')
        cls.employee = cls._create_web_phone_user('inventory_employee')
        cls.config = cls.env['ir.config_parameter'].sudo()
        cls.numbers = cls.env['connect.telnyx.number']
        cls.number, cls.ignored = cls.numbers.create([
            {'phone_number': '+12025550000', 'sid': 'first'},
            {'phone_number': '+12025550001', 'sid': 'ignored', 'is_ignored': True}])

    def setUp(self):
        super().setUp()
        self.remote = {
            'phone_numbers': [
                {'id': 'first', 'phone_number': self.number.phone_number, 'connection_id': 'old'},
                {'id': 'ignored', 'phone_number': self.ignored.phone_number, 'connection_id': 'keep'}],
            'phone_numbers/messaging': [
                {'id': 'first', 'phone_number': self.number.phone_number,
                 'features': {'sms': None, 'mms': None}, 'eligible_messaging_products': [None]}],
            'texml_applications': [{'id': 'app', 'friendly_name': 'Number Calls',
                                    'voice_url': 'https://old.example.test/hooks?private=hidden'}],
            'messaging_profiles': [{'id': 'profile', 'name': 'Odoo Connect'}],
        }

    def carrier(self, method, path, **kwargs):
        self.assertEqual(method, 'GET')
        if path == 'whoami':
            return {'data': {'organization_id': 'org-inventory'}}
        rows = self.remote[path]
        return {'data': rows, 'meta': {'page_number': 1, 'total_pages': 1, 'total_results': len(rows)}}

    def test_upgrade_clears_only_the_unreviewed_sync_default(self):
        for binding, expected in ((False, False), (self.settings._telnyx_installation_key(), True)):
            self.config.set_param(BINDING, binding)
            self.settings.set_param('telnyx_auto_sync', True)
            self.env.flush_all()
            reset_unreviewed_sync(self.env.cr)
            reset_unreviewed_sync(self.env.cr)
            self.settings.invalidate_model(['telnyx_auto_sync'])
            self.assertEqual(self.settings.get_param('telnyx_auto_sync'), expected)
            self.assertEqual(self.settings.get_param('telnyx_account_sid'), 'org-inventory')
            self.assertTrue(self.ignored.is_ignored)

    def test_preview_authorize_and_sync_are_distinct(self):
        self.config.set_param(BINDING, False)
        self.settings.set_param('telnyx_verify_channels', 'sms_whatsapp_call')
        self.settings.set_param('telnyx_lookup_access', 'admin')
        self.settings.set_param('telnyx_lookup_cnam', True)
        self.settings.set_param('telnyx_allow_reservations', True)
        self.settings.set_param('telnyx_allow_orders', True)
        self.settings.set_param('telnyx_auto_sync', True)
        self.settings.set_param('telnyx_monitor_account', True)
        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=self.carrier), \
                patch.object(type(self.settings), 'telnyx_sync') as sync:
            review = self.settings.telnyx_review_sync()
            self.assertEqual(review['binding'], 'unbound')
            self.assertNotIn('private=hidden', str(review))
            row = next(r for r in review['rows'] if r['id'] == 'ignored')
            self.assertEqual(row['before'], row['after'])
            self.assertEqual(row['action'], 'Ignored')
            self.settings.telnyx_confirm_sync(review['when'], review['signature'], 'authorize')
            self.assertEqual(self.settings.get_param('telnyx_verify_channels'), 'sms')
            sync.assert_not_called()
            self.assertFalse(self.settings.get_param('telnyx_allow_orders'))
            self.assertFalse(self.settings.get_param('telnyx_allow_reservations'))
            self.assertEqual(self.settings.get_param('telnyx_lookup_access'), 'off')
            self.assertFalse(self.settings.get_param('telnyx_lookup_cnam'))
            self.assertFalse(self.settings.get_param('telnyx_auto_sync'))
            self.assertFalse(self.settings.get_param('telnyx_monitor_account'))
            review = self.settings.telnyx_review_sync()
            self.assertEqual(review['binding'], 'ready')
            self.settings.telnyx_confirm_sync(review['when'], review['signature'], 'apply')
            sync.assert_called_once()

    def test_reviewed_sync_restores_number_calls_for_connect_admin_only(self):
        admin = self.employee.user
        self._grant_group(admin, 'connect.group_admin')
        self.assertFalse(admin.has_group('base.group_system'))
        self.numbers.get_number_app(create_if_missing=False).unlink()
        self.remote.update(phone_numbers=[], texml_applications=[])
        self.settings.set_param('telnyx_outbound_voice_profile_id', 'existing-profile')
        settings = self.settings.with_user(admin)
        client = Mock()
        client.texml_applications.create.side_effect = self._create_application
        with patch.object(type(settings), '_telnyx_api_request', side_effect=self.carrier), \
                patch.object(type(settings), 'get_telnyx_client', return_value=client):
            plan = settings._telnyx_sync_snapshot()
            self.assertIn('Number Calls', [service['name'] for service in plan['services']])
            apps = settings._telnyx_reviewed_settings(plan).env['connect.telnyx.texml']
            apps.sync()
            restored = self.numbers.get_number_app(create_if_missing=False)
            self.assertEqual(restored.sid, 'restored-app')
            self.assertFalse(restored.texpy)
            with self.assertRaises(AccessError):
                apps.create({'name': 'Manual handler', 'code_type': 'model_method',
                             'model': 'connect.telnyx.number', 'method': 'route_call'})

    def test_changed_inventory_and_expired_signature(self):
        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=self.carrier), \
                patch.object(type(self.settings), 'telnyx_sync') as sync:
            plan = self.settings.telnyx_review_sync()
            self.remote['phone_numbers'][0]['connection_id'] = 'another'
            for when, signature in [(0, plan['signature']), (plan['when'], 'wrong'),
                                    (plan['when'], plan['signature'])]:
                with self.assertRaises(UserError):
                    self.settings.telnyx_confirm_sync(when, signature, 'apply')
            sync.assert_not_called()

    def test_messaging_inventory_alone_can_reserve_an_assistant_number(self):
        self.remote['messaging_profiles'].append({'id': 'assistant', 'ai_assistant_id': 'bot'})
        item = self.remote['phone_numbers/messaging'][0]
        item.update(messaging_profile_id='assistant', features={'sms': {'domestic_two_way': True}})
        self.settings.set_param('telnyx_messaging_profile_id', 'profile')
        client = Mock()
        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=self.carrier), \
                patch.object(type(self.settings), 'get_telnyx_client', return_value=client), \
                patch.object(type(self.numbers), 'get_number_app', return_value=SimpleNamespace(sid='voice')):
            plan = self.settings._telnyx_sync_snapshot()
            row = next(r for r in plan['rows'] if r['id'] == 'first')
            self.assertEqual((row['profile'], row['messaging'], row['next_profile']), ('assistant',) * 3)
            self.settings._telnyx_reviewed_settings(plan).env['connect.telnyx.number'].sync()
            self.remote['phone_numbers'][0]['messaging_profile_id'] = 'profile'
            with self.assertRaisesRegex(ValidationError, 'Conflicting'):
                self.settings._telnyx_sync_snapshot()
            client.phone_numbers.messaging.update.assert_not_called()

    def test_new_assistant_assignment_after_review_stops_sync(self):
        item = self.remote['phone_numbers/messaging'][0]
        item['features']['sms'] = {'domestic_two_way': True}
        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=self.carrier), \
                patch.object(type(self.numbers), 'update_telnyx_number') as update:
            plan = self.settings._telnyx_sync_snapshot()
            numbers = self.settings._telnyx_reviewed_settings(plan).env['connect.telnyx.number']
            self.remote['messaging_profiles'].append({'id': 'assistant', 'ai_assistant_id': 'bot'})
            item['messaging_profile_id'] = 'assistant'
            with self.assertRaisesRegex(ValidationError, 'routing changed'):
                numbers.sync()
            update.assert_not_called()

    def test_sync_excludes_assistant_profiles_even_with_matching_name(self):
        self.settings.set_param('telnyx_messaging_profile_id', False)
        ai = {'id': 'assistant', 'name': 'Odoo Connect', 'ai_assistant_id': 'agent'}
        profiles = self.remote['messaging_profiles']
        profiles.insert(0, ai)
        self.remote['phone_numbers'][0]['messaging_profile_id'] = ai['id']
        client = Mock()
        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=self.carrier), \
                patch.object(type(self.settings), 'get_telnyx_client', return_value=client):
            plan = self.settings._telnyx_sync_snapshot()
            self.assertEqual(plan['services'][-1]['id'], 'profile')
            self.assertEqual(plan['rows'][0]['messaging'], 'assistant')
            reviewed = self.settings._telnyx_reviewed_settings(plan)
            self.settings.set_param('telnyx_messaging_profile_id', 'profile')
            self.settings.set_param('telnyx_auto_sync', True)
            with patch.object(type(self.number), 'get_number_app') as app:
                self.number.friendly_name = 'Renamed'
                self.number.is_ignored = True
                self.number.is_ignored = False
            app.assert_not_called()
            client.phone_numbers.update.assert_called_once_with(self.number.sid, customer_reference='Renamed')
            client.phone_numbers.messaging.update.assert_not_called()
            self.settings.set_param('telnyx_messaging_profile_id', False)
            profiles[1]['ai_assistant_id'] = 'another'
            with self.assertRaises(ValidationError):
                reviewed._ensure_telnyx_messaging_profile()
            client.messaging_profiles.update.assert_not_called()
            self.assertFalse(self.settings._telnyx_sync_snapshot()['services'][-1]['id'])

    def test_preview_and_apply_keep_public_prefix(self):
        client = Mock()
        self.config.set_param('connect.api_url', 'https://example.test/odoo')
        self.config.set_param(BINDING, self.settings._telnyx_installation_key())
        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=self.carrier), \
                patch.object(type(self.settings), 'get_telnyx_client', return_value=client):
            plan = self.settings._telnyx_sync_snapshot()
            self.assertEqual(plan['services'][-1]['after'], 'example.test/odoo/telnyx/webhook/message')
            self.settings._telnyx_reviewed_settings(plan)._ensure_telnyx_messaging_profile()
            self.assertEqual(client.messaging_profiles.update.call_args.kwargs['webhook_url'],
                             'https://example.test/odoo/telnyx/webhook/message')

    def test_reviewed_matching_webhook_skips_update_and_saves_profile(self):
        self.settings.set_param('telnyx_messaging_profile_id', False)
        self.remote['messaging_profiles'][0].update(
            webhook_url='https://odoo.example.test/telnyx/webhook/message',
            whitelisted_destinations=['*'])
        client = Mock()
        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=self.carrier), \
                patch.object(type(self.settings), 'get_telnyx_client', return_value=client):
            reviewed = self.settings._telnyx_reviewed_settings(self.settings._telnyx_sync_snapshot())
            self.assertEqual(reviewed._ensure_telnyx_messaging_profile(), 'profile')
            self.assertEqual(self.settings.get_param('telnyx_messaging_profile_id'), 'profile')
            client.messaging_profiles.update.assert_not_called()
            client.messaging_profiles.create.assert_not_called()

    def test_sync_uses_only_the_reviewed_messaging_profile(self):
        client = Mock()
        client.messaging_profiles.list.return_value = [SimpleNamespace(id='other', name='Odoo Connect')]
        self.remote['messaging_profiles'].append({'id': 'other', 'name': 'Odoo Connect'})
        self.settings.set_param('telnyx_messaging_profile_id', False)
        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=self.carrier), \
                patch.object(type(self.settings), 'get_telnyx_client', return_value=client):
            reviewed = self.settings._telnyx_reviewed_settings(self.settings._telnyx_sync_snapshot())
            self.assertEqual(reviewed._ensure_telnyx_messaging_profile(), 'profile')
            self.assertEqual(client.messaging_profiles.update.call_args.args[0], 'profile')
            self.assertEqual(self.settings.get_param('telnyx_messaging_profile_id'), 'profile')
            client.messaging_profiles.update.side_effect = ValidationError('404 not found')
            with self.assertRaises(ValidationError):
                reviewed._ensure_telnyx_messaging_profile()
            client.messaging_profiles.list.assert_not_called()
            client.messaging_profiles.create.assert_not_called()

    def test_route_changed_after_confirmation_stops_did_updates(self):
        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=self.carrier), \
                patch.object(type(self.numbers), 'update_telnyx_number') as update:
            plan = self.settings._telnyx_sync_snapshot()
            numbers = self.settings._telnyx_reviewed_settings(plan).env['connect.telnyx.number']
            for field in ('connection_id', 'messaging_profile_id'):
                with patch.dict(self.remote['phone_numbers'][0], {field: 'another-service'}):
                    with self.assertRaisesRegex(ValidationError, 'routing changed'):
                        numbers.sync()
            update.assert_not_called()

    def test_incomplete_inventory_never_applied(self):
        with patch.object(type(self.settings), '_telnyx_api_request',
                          return_value={'data': [], 'meta': {'page_number': 1, 'total_pages': 1, 'total_results': 10}}):
            with self.assertRaises(UserError):
                self.settings._telnyx_inventory('phone_numbers')
        with patch.object(type(self.settings), '_telnyx_api_request',
                          return_value={'data': {'organization_id': 'other-account'}}):
            with self.assertRaises(UserError):
                self.settings.telnyx_review_sync()

    def test_transport_errors_never_quote_the_key_or_a_number(self):
        for error in (requests.exceptions.InvalidHeader('Bearer private-key'),
                      requests.exceptions.ConnectionError('/v2/phone_numbers?number=private-key'),
                      ValueError('Bearer private-key')):
            with patch('requests.request', side_effect=error), self.assertRaises(UserError) as failure:
                self.settings._telnyx_api_request('GET', 'balance')
            self.assertNotIn('private-key', str(failure.exception))
            self.assertIn(type(error).__name__, str(failure.exception))

    def test_saved_key_drops_pasted_whitespace(self):
        form = self.settings.search([], limit=1)
        form.write({'display_telnyx_api_key': ' new-key\n'})
        self.assertEqual(form.telnyx_api_key, 'new-key')
        self.assertEqual(form.display_telnyx_api_key, '*' * 7)

    def test_copy_and_neutralization_block_mutations(self):
        self.assertEqual(self.settings._telnyx_binding_state(), 'ready')
        self.config.set_param('connect.api_url', 'https://restored.example.test')
        self.assertEqual(self.settings._telnyx_binding_state(), 'moved')
        with patch('requests.request') as send:
            with self.assertRaises(UserError):
                self.settings._telnyx_api_request('POST', 'number_orders', payload={})
            with self.assertRaises(UserError):
                self.number.update_telnyx_number(Mock())
            with self.assertRaises(UserError):
                self.env['connect.telnyx.outgoing_callerid'].sudo().sync()
            with self.assertRaises(UserError):
                self.settings.get_telnyx_client()
            self.config.set_param('database.is_neutralized', 'True')
            with self.assertRaises(UserError):
                self.settings.telnyx_review_sync()
            with self.assertRaises(UserError):
                self.settings._telnyx_api_request('POST', 'texml/Accounts/one/Calls')
            send.assert_not_called()

    def test_admin_only_and_local_writes_do_not_touch_carrier(self):
        form = self.settings.search([], limit=1)
        self.assertEqual(form.action_telnyx_review_sync()['tag'], 'connect_telnyx.sync_review')
        self.assertNotEqual(getattr(type(form).action_telnyx_review_sync, '_api', None), 'model')
        reader = self.settings.with_user(self.employee.user)
        with self.assertRaises(AccessError):
            reader.telnyx_review_sync()
        with self.assertRaises(AccessError):
            reader.telnyx_confirm_sync(0, '', 'authorize')
        with self.assertRaises(AccessError):
            self.numbers.with_user(self.employee.user).sync()
        self.settings.set_param('telnyx_auto_sync', True)
        with patch.object(type(self.settings), 'get_telnyx_client') as client:
            with self.assertRaises(AccessError):
                reader.env['connect.telnyx.outgoing_callerid'].sync()
            self.number.write({'destination': 'user', 'user': self.employee.id})
            self.number.write({'closed_message': 'Closed'})
            client.assert_not_called()

    def test_routing_is_unavailable_through_rpc(self):
        from odoo import release
        if release.version_info[0] >= 19:
            from odoo.service.model import get_public_method

        targets = {
            'connect.settings': ['get_telnyx_client', 'get_telnyx_external_call_route'],
            'connect.telnyx.texml': ['render', 'render_texml', 'create_telnyx_app'],
            'connect.telnyx.ai_assistant': ['render'],
            'connect.telnyx.domain': ['route_call', 'originate_external_call'],
            'connect.telnyx.number': ['route_call', 'render_inbound', 'render'],
            'connect.telnyx.callflow': ['gather_action', 'on_call_action', 'render'],
            'connect.telnyx.exten': ['render'],
            'connect.telnyx.mailbox': ['render'],
            'connect.telnyx.queue': ['render', 'on_call_action'],
            'connect.telnyx.ring_group': ['render', 'on_call_action'],
            'connect.user': ['telnyx_render', 'telnyx_on_call_action', 'get_user_by_telnyx_uri'],
            'connect.call': ['telnyx_on_call_action', 'on_telnyx_vm_recording_status'],
            'connect.channel': ['telnyx_connect_notify'],
            'connect.recording': ['telnyx_attach_ai_audio'],
            'connect.message': ['telnyx_client_send'],
            'connect.telnyx.whatsapp_sender': ['chatter_post'],
            'connect.telnyx.rcs_agent': ['chatter_post'],
        }
        for model, names in targets.items():
            record = self.env[model].with_user(self.employee.user)
            for method in names:
                with self.subTest(model=model, method=method):
                    if release.version_info[0] >= 19:
                        with self.assertRaises(AccessError):
                            get_public_method(record, method)
                    else:
                        self.assertTrue(getattr(getattr(record, method), '_api_private', False))

    def test_archival_preserves_ignored_and_reactivation(self):
        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=self.carrier), \
                patch.object(type(self.settings), 'get_telnyx_client'), \
                patch.object(type(self.numbers), 'update_telnyx_number') as update:
            self.remote['phone_numbers'] = []
            self.numbers.sudo().sync()
            self.assertFalse(self.number.active)
            self.assertTrue(self.ignored.active)
            self.assertTrue(self.number.exists())
            self.remote['phone_numbers'] = [{'id': 'first', 'phone_number': self.number.phone_number}]
            with self.assertRaises(ValidationError):
                self.numbers.sudo().with_context(telnyx_reviewed_numbers=()).sync()
            self.numbers.sudo().sync()
            self.assertTrue(self.number.active)
            update.assert_called_once()

    def test_only_one_active_route_after_copy_create_edit_or_unarchive(self):
        phone = self.number.phone_number
        with self.assertRaisesRegex(ValidationError, 'active route'), self.env.cr.savepoint():
            self.number.copy()
        with self.assertRaisesRegex(ValidationError, 'active route'), self.env.cr.savepoint():
            self.numbers.with_context(active_test=False).create({'phone_number': phone})
        other = self.numbers.create({'phone_number': '+12025550002'})
        with self.assertRaisesRegex(ValidationError, 'active route'), self.env.cr.savepoint():
            other.phone_number = phone
        self.number.active = False
        replacement = self.numbers.create({'phone_number': phone, 'sid': 'repurchased'})
        with self.assertRaisesRegex(ValidationError, 'active route'), self.env.cr.savepoint():
            self.number.action_unarchive()
        self.assertEqual(self.numbers.search([('phone_number', '=', phone)]), replacement)
        self.assertFalse(self.number.active)

    def test_sync_does_not_restore_archive_over_manual_route(self):
        self.number.active = False
        manual = self.numbers.create({'phone_number': self.number.phone_number,
                                      'destination': 'user', 'user': self.employee.id})
        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=self.carrier), \
                patch.object(type(self.settings), 'get_telnyx_client'), \
                patch.object(type(self.numbers), 'update_telnyx_number') as update:
            for action in (self.settings.telnyx_review_sync, self.numbers.sudo().sync):
                with self.assertRaisesRegex(ValidationError, 'archived routes'):
                    action()
            update.assert_not_called()
            self.assertFalse(self.number.active)
            self.assertTrue(manual.active)
            self.remote['phone_numbers'][0]['id'] = 'new-owner'
            self.numbers.sudo().sync()
            self.assertEqual(manual.sid, 'new-owner')
            self.assertFalse(self.number.active)
            update.assert_called_once()

    def test_reassigned_id_or_failed_number_row_keeps_assignments(self):
        callers = self.env['connect.telnyx.outgoing_callerid'].sudo()
        caller = callers.create({'number': self.number.phone_number, 'sid': 'first',
                                 'friendly_name': 'Saved', 'is_default': True})
        caller.with_context(reputation_service=INTERNAL).write({'reputation_snapshot': '{"risk":"high"}'})
        self.employee.telnyx_outgoing_callerid = caller
        for item in ({'id': 'first', 'phone_number': '+12025550009'},
                     {'id': 'replacement', 'phone_number': self.number.phone_number, 'errors': ['refused']}):
            self.remote['phone_numbers'] = [item]
            with patch.object(type(self.settings), '_telnyx_api_request', side_effect=self.carrier), \
                    patch.object(type(self.numbers), 'update_telnyx_number') as update:
                for action in (self.settings.telnyx_review_sync, self.numbers.sudo().sync, callers.sync):
                    with self.assertRaises(UserError):
                        action()
                update.assert_not_called()
            self.assertTrue(caller.exists() and caller.is_default)
            self.assertEqual(caller.sid, 'first')
            self.assertEqual(caller.number, self.number.phone_number)
            self.assertEqual(caller.reputation_snapshot, '{"risk":"high"}')
            self.assertEqual(self.employee.telnyx_outgoing_callerid, caller)

    def test_incomplete_or_changed_numbers_keep_routes_and_caller_ids(self):
        callers = self.env['connect.telnyx.outgoing_callerid'].sudo()
        caller = callers.create({'number': self.number.phone_number, 'sid': 'first', 'friendly_name': 'Saved'})
        reviewed = (('first', caller.number), ('ignored', self.ignored.phone_number))
        first = {'id': 'first', 'phone_number': caller.number, 'customer_reference': 'Changed'}
        for rows, total in (([], 1), ([first], 2), ([first], 1),
                            ([first, dict(first, id='second')], 2),
                            ([first, {'id': 'ignored', 'phone_number': None}], 2)):
            response = {'data': rows, 'meta': {'page_number': 1, 'total_pages': 1, 'total_results': total}}
            with self.subTest(rows=rows, total=total), patch.object(
                    type(self.settings), '_telnyx_api_request', return_value=response), patch.object(
                    type(self.numbers), 'update_telnyx_number') as update:
                for model in (self.numbers.sudo(), callers):
                    with self.assertRaises(UserError):
                        model.with_context(telnyx_reviewed_numbers=reviewed).sync()
                update.assert_not_called()
                self.assertTrue(self.number.active)
                self.assertTrue(caller.exists())
                self.assertEqual(caller.friendly_name, 'Saved')

    def test_caller_id_sync_checks_every_page_before_removing_stale_numbers(self):
        callers = self.env['connect.telnyx.outgoing_callerid'].sudo()
        stale = callers.create({'number': '+12025550006', 'sid': 'gone', 'friendly_name': 'Stale'})
        rows = self.remote['phone_numbers']
        reviewed = tuple((item['id'], item['phone_number']) for item in rows)
        pages = [{'data': [row], 'meta': {'page_number': i, 'page_size': 1, 'total_pages': 2, 'total_results': 2}}
                 for i, row in enumerate(rows, 1)]
        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=pages):
            callers.with_context(telnyx_reviewed_numbers=reviewed).sync()
        self.assertFalse(stale.exists())
        self.assertEqual(set(callers.search([]).mapped('number')), {phone for sid, phone in reviewed})

    def test_malformed_capabilities_preserve_current_profile(self):
        self.remote['phone_numbers'][0]['messaging_profile_id'] = 'keep'
        item = self.remote['phone_numbers/messaging'][0]
        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=self.carrier):
            for changes in ({'features': ['sms']}, {'eligible_messaging_products': 'unknown'},
                            {'eligible_messaging_products': [True]}):
                self.remote['phone_numbers/messaging'] = [dict(item, **changes)]
                row = next(r for r in self.settings.telnyx_review_sync()['rows'] if r['id'] == 'first')
                self.assertEqual(row['messaging'], 'unknown')
                self.assertEqual(row['next_profile'], 'keep')

    def test_profile_changes_follow_the_reviewed_messaging_capabilities(self):
        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=self.carrier):
            plan = self.settings.telnyx_review_sync()
            row = next(r for r in plan['rows'] if r['id'] == 'first')
            self.assertEqual(row['messaging'], 'unavailable')
            self.assertEqual(row['profile'], row['next_profile'])
            self.remote['phone_numbers/messaging'][0]['features']['sms'] = {'domestic_two_way': True}
            with self.assertRaises(UserError):
                self.settings.telnyx_confirm_sync(plan['when'], plan['signature'], 'apply')
            row = next(r for r in self.settings.telnyx_review_sync()['rows'] if r['id'] == 'first')
            self.assertEqual(row['messaging'], 'available')
            self.assertEqual(row['next_profile'], 'profile')
            self.remote['phone_numbers/messaging'] = []
            row = next(r for r in self.settings.telnyx_review_sync()['rows'] if r['id'] == 'first')
            self.assertEqual(row['messaging'], 'unknown')
            self.assertEqual(row['profile'], row['next_profile'])
        client = Mock()
        self.settings.set_param('telnyx_messaging_profile_id', 'profile')
        with patch.object(type(self.numbers), 'get_number_app', return_value=SimpleNamespace(sid='voice')):
            self.number.with_context(telnyx_reviewed_messaging=()).update_telnyx_number(client)
            client.phone_numbers.messaging.update.assert_not_called()
            self.number.with_context(telnyx_reviewed_messaging=('first',)).update_telnyx_number(client)
            client.phone_numbers.messaging.update.assert_called_once_with('first', messaging_profile_id='profile')
