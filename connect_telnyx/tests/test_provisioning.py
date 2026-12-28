"""Remote resource recovery, ownership and deletion through the normal ORM paths."""
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged
from odoo.tools import mute_logger

from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxProvisioning(TelnyxTestCommon):

    def setUp(self):
        super().setUp()
        self.settings = self.env['connect.settings'].sudo()
        self.settings.set_param('telnyx_outbound_voice_profile_id', 'voice-profile')
        self.app = self.domain.application
        self.app.sid = 'route-app'
        self.client = Mock()
        self.apps = self.client.texml_applications
        self.connections = self.client.credential_connections
        self.connections.create.return_value.data.id = 'replacement'
        self.startPatcher(patch.object(type(self.settings), 'get_telnyx_client', return_value=self.client))

    def test_domain_replacement_checks_invitations_before_remote_create(self):
        user = self._create_web_phone_user('linked_office')
        device = self.env['connect.telnyx.device'].create({'name': 'Office', 'employee_id': user.id})
        with patch.object(type(self.settings), '_telnyx_identity', return_value='office-account'):
            device.action_invite()
        with self.assertRaisesRegex(ValidationError, 'Revoke the additional'):
            self.domain.create_telnyx_domain(self.client)
        self.connections.create.assert_not_called()
        self.assertEqual(self.domain.sid, 'connection-test')

    def test_manual_number_edits_wait_for_inventory_id(self):
        number = self.env['connect.telnyx.number'].create({'phone_number': '+12025550983'})
        self.settings.set_param('telnyx_auto_sync', True)
        number.write({'friendly_name': 'Office'})
        number.write({'is_ignored': True})
        number.write({'is_ignored': False})
        self.client.phone_numbers.update.assert_not_called()
        self.client.phone_numbers.messaging.update.assert_not_called()
        self.assertFalse(number.sid)
        self.assertEqual(number.friendly_name, 'Office')

    def test_domain_sync_repairs_missing_connection_and_reissues_both_credentials(self):
        user = self._create_web_phone_user(
            'reprovision', telnyx_client_credential_sid='old-browser',
            telnyx_sip_enabled=True, telnyx_sip_credential_sid='old-desk',
            telnyx_sip_username='old-user', telnyx_sip_password='old-password')
        self.connections.list.return_value = [SimpleNamespace(id='unmanaged')]
        credentials = self.client.with_options.return_value.telephony_credentials
        credentials.create.side_effect = [
            Mock(data=SimpleNamespace(id='desk', sip_username='desk-user', sip_password='fresh')),
            Mock(data=SimpleNamespace(id='web', sip_username='web-user')),
        ]
        # Sync scans every local domain. Only the fixture belongs to the
        # simulated account, even on a database with existing Practice phones.
        search = self.domain.search

        def fixture_domains(domain, *args, **kwargs):
            return search([('id', '=', self.domain.id), *domain], *args, **kwargs)

        with patch.object(type(self.domain), 'search', side_effect=fixture_domains):
            self.domain.sync()
        self.assertEqual(self.domain.sid, 'replacement')
        self.assertFalse(self.domain.search([('sid', '=', 'unmanaged')]))
        self.connections.delete.assert_not_called()
        self.connections.update.assert_not_called()
        self.connections.create.assert_called_once()
        params = self.connections.create.call_args.kwargs
        self.assertEqual(params['user_name'], self.domain.connection_username)
        self.assertEqual(params['sip_uri_calling_preference'], 'internal')
        self.assertEqual(params['outbound'], {'outbound_voice_profile_id': 'voice-profile'})
        self.assertEqual(self.client.with_options.call_args_list, [call(max_retries=0)] * 2)
        self.client.telephony_credentials.create.assert_not_called()
        self.assertEqual(credentials.create.call_args_list, [
            call(connection_id='replacement', name=f'odoo-{channel}-{user.id}')
            for channel in ('sip', 'client')])
        credentials.delete.assert_not_called()
        self.client.telephony_credentials.delete.assert_not_called()
        self.assertEqual((user.telnyx_sip_credential_sid, user.telnyx_sip_username,
                          user.telnyx_sip_password), ('desk', 'desk-user', 'fresh'))
        self.assertEqual((user.telnyx_client_credential_sid, user.telnyx_client_username),
                         ('web', 'web-user'))

    def test_next_sync_recovers_missing_phone_without_replacing_working_login(self):
        user = self._create_web_phone_user(
            'recover_desk', telnyx_client_credential_sid='working-web', telnyx_sip_enabled=True)
        self.connections.list.return_value = [SimpleNamespace(id=self.domain.sid)]
        credentials = self.client.with_options.return_value.telephony_credentials
        credentials.create.side_effect = [
            ValidationError('Temporary failure'),
            Mock(data=SimpleNamespace(id='desk', sip_username='desk-user', sip_password='fresh')),
        ]
        self.domain._create_user_credentials_for_domain(self.client)
        self.assertFalse(user.telnyx_sip_credential_sid)
        with patch.object(type(self.domain), 'search', return_value=self.domain):
            self.domain.sync()
            self.domain.sync()
        self.assertEqual(user.telnyx_sip_credential_sid, 'desk')
        self.assertEqual(user.telnyx_client_credential_sid, 'working-web')
        self.assertEqual(credentials.create.call_count, 2)
        self.client.telephony_credentials.delete.assert_not_called()

    def test_sync_two_live_domains_keeps_their_apps_and_phones(self):
        app = self.env['connect.telnyx.texml'].with_context(install_mode=True).create({
            'name': 'Second office app', 'code_type': 'model_method', 'model': 'connect.telnyx.domain',
            'method': 'route_call', 'sid': 'office-app'})
        second = self.domain.with_context(no_telnyx_create=True).create({
            'friendly_name': 'Second office', 'subdomain': 'second-office',
            'application': app.id, 'sid': 'office-connection'})
        first_phone = self._create_web_phone_user('first_office', telnyx_client_credential_sid='first-web')
        second_phone = self._create_web_phone_user(
            'second_office', telnyx_domain=second.id, telnyx_client_credential_sid='second-web')
        domains = self.domain | second
        self.connections.list.return_value = [SimpleNamespace(id=d.sid) for d in domains]
        search = domains.search

        def fixture_domains(domain, *args, **kwargs):
            return search([('id', 'in', domains.ids), *domain], *args, **kwargs)

        with patch.object(type(domains), 'search', side_effect=fixture_domains):
            self.domain.sync()
            self.domain.sync()
        for domain in domains:
            expected = call(domain.application.sid, friendly_name=domain.application.name,
                            voice_url=domain.application.voice_url, inbound={
                                'sip_subdomain': domain.subdomain, 'sip_subdomain_receive_settings': 'only_my_connections'})
            self.assertEqual(self.apps.update.call_args_list.count(expected), 2)
        self.assertEqual((first_phone.telnyx_client_credential_sid, second_phone.telnyx_client_credential_sid),
                         ('first-web', 'second-web'))
        self.connections.create.assert_not_called()
        self.connections.delete.assert_not_called()
        self.client.with_options.assert_not_called()
        self.client.telephony_credentials.delete.assert_not_called()

    def test_star_extension_keeps_other_outbound_calls_working(self):
        user = self._create_web_phone_user('star_extension')
        self.env['connect.telnyx.exten'].create({'number': '*55', 'dst': f'connect.user,{user.id}'})
        request = {'Caller': f'sip:{user.telnyx_client_username}@sip.telnyx.com'}
        with patch.object(type(self.env['connect.call']), '_telnyx_route_active', return_value=True), \
                patch.object(type(self.domain), 'originate_external_call', return_value='outbound') as dial:
            request['To'] = f'sip:*55@{self.domain.domain_name}'
            self.assertIn('<Dial', str(self.domain.route_call(request)))
            dial.assert_not_called()
            request['To'] = f'sip:+12025550099@{self.domain.domain_name}'
            self.assertEqual(self.domain.route_call(request), 'outbound')
            dial.assert_called_once()

    def test_rename_updates_internal_routing_without_rotating_credentials(self):
        self.settings.set_param('telnyx_auto_sync', True)
        self.domain.write({'friendly_name': 'New office', 'subdomain': 'new-office'})
        self.connections.update.assert_called_once_with(
            'connection-test', connection_name='New office', sip_uri_calling_preference='internal',
            outbound={'outbound_voice_profile_id': 'voice-profile'})
        self.apps.update.assert_called_once_with(
            'route-app', friendly_name=self.app.name, voice_url=self.app.voice_url,
            inbound={'sip_subdomain': 'new-office', 'sip_subdomain_receive_settings': 'only_my_connections'})
        self.connections.create.assert_not_called()
        self.client.telephony_credentials.create.assert_not_called()
        self.client.with_options.return_value.telephony_credentials.create.assert_not_called()

    def test_conflict_rolls_back_rename_without_creating_another_connection(self):
        self.settings.set_param('telnyx_auto_sync', True)
        self.apps.update.side_effect = RuntimeError('subdomain must be unique')
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.domain.subdomain = 'taken'
        self.apps.update.assert_called_once()
        self.assertEqual(self.domain.subdomain, 'test-connect')
        self.connections.create.assert_not_called()

    def _switch_application(self, results):
        """Move the domain while its previous application holds the subdomain."""
        replacement = self.app.with_context(install_mode=True).create({'name': 'New route', 'sid': 'new-app'})
        self.settings.set_param('telnyx_auto_sync', True)
        self.apps.list.return_value = [
            SimpleNamespace(id='foreign', inbound=None),
            SimpleNamespace(id='route-app', inbound=SimpleNamespace(sip_subdomain='test-connect'))]
        self.apps.update.side_effect = results
        self.domain.application = replacement

    def _subdomain_updates(self):
        return [(c.args[0], c.kwargs['inbound']['sip_subdomain']) for c in self.apps.update.call_args_list]

    def test_application_switch_moves_the_subdomain(self):
        self._switch_application([RuntimeError('has already been taken'), None, None])
        self.assertEqual(self._subdomain_updates(), [
            ('new-app', 'test-connect'), ('route-app', ''), ('new-app', 'test-connect')])

    def test_failed_application_switch_returns_the_subdomain(self):
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self._switch_application([
                RuntimeError('has already been taken'), None, RuntimeError('unavailable'), None])
        self.assertEqual(self._subdomain_updates()[-1], ('route-app', 'test-connect'))

    def test_subdomain_of_an_unknown_application_is_not_released(self):
        self.settings.set_param('telnyx_auto_sync', True)
        self.apps.list.return_value = [
            SimpleNamespace(id='foreign', inbound=SimpleNamespace(sip_subdomain='taken'))]
        self.apps.update.side_effect = RuntimeError('has already been taken')
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.domain.subdomain = 'taken'
        self.apps.update.assert_called_once()

    @mute_logger('odoo.addons.connect_telnyx.models.domain')
    def test_failed_domain_creation_removes_the_new_connection(self):
        self.apps.list.return_value = []
        self.apps.update.side_effect = RuntimeError('has already been taken')
        for cleanup in (None, RuntimeError('unavailable')):
            self.connections.delete.reset_mock()
            self.connections.delete.side_effect = cleanup
            with self.assertRaisesRegex(ValidationError, 'already been taken'), self.env.cr.savepoint():
                self.domain.create_domain(self.client)
            self.connections.delete.assert_called_once_with('replacement')
        self.assertEqual(self.domain.sid, 'connection-test')

    def test_delete_protection_and_live_phones_precede_remote_detach(self):
        user = self._create_web_phone_user('keep_domain')
        self.settings.set_param('telnyx_auto_sync', True)
        with self.assertRaisesRegex(ValidationError, 'protection'):
            self.domain.unlink()
        self.domain.delete_protection = False
        with self.assertRaisesRegex(ValidationError, 'Disable'):
            self.domain.unlink()
        self.assertFalse(self.client.mock_calls)
        user.telnyx_client_enabled = False
        self.domain.unlink()
        self.client.assert_has_calls([
            call.texml_applications.update(
                'route-app', friendly_name=self.app.name, voice_url=self.app.voice_url,
                inbound={'sip_subdomain': '', 'sip_subdomain_receive_settings': 'only_my_connections'}),
            call.credential_connections.delete('connection-test'),
        ])
        self.assertTrue(self.app.exists())
        self.assertFalse(self.domain.exists())

    def test_domain_reference_blocks_the_entire_application_delete(self):
        spare = self.app.with_context(install_mode=True).create({'name': 'Spare', 'sid': 'spare'})
        self.settings.set_param('telnyx_auto_sync', True)
        with self.assertRaisesRegex(ValidationError, 'SIP domain'):
            (spare | self.app).unlink()
        self.apps.delete.assert_not_called()
        self.assertTrue(self.domain.application.exists())
        spare.unlink()
        self.apps.delete.assert_called_once_with('spare')
        self.assertFalse(spare.exists())

    def test_template_content_does_not_update_the_remote_application(self):
        self.settings.set_param('telnyx_auto_sync', True)
        self.app.texml = '<Response><Hangup/></Response>'
        self.apps.update.assert_not_called()
        self.app.name = 'Renamed route'
        self.apps.update.assert_called_once()

    def test_app_recovery_requires_a_confirmed_404(self):
        spare = self.app.with_context(install_mode=True).create({'name': 'Spare', 'sid': 'spare'})
        self.settings.set_param('telnyx_auto_sync', True)
        denied = RuntimeError('403 request 404123')
        denied.status_code = 403
        self.apps.update.side_effect = denied
        with self.assertRaisesRegex(RuntimeError, '403'):
            spare.update_telnyx_app(self.client)
        self.apps.create.assert_not_called()
        self.apps.list.assert_not_called()
        self.apps.delete.side_effect = denied
        with self.assertRaisesRegex(RuntimeError, '403'), self.env.cr.savepoint():
            spare.unlink()
        self.assertEqual(spare.exists().sid, 'spare')
        missing = RuntimeError('Gone')
        missing.status_code = 404
        self.apps.delete.side_effect = missing
        spare.unlink()
        self.assertFalse(spare.exists())

    def test_missing_app_adopts_exact_remote_name_and_rebinds_callbacks(self):
        missing = RuntimeError('Gone')
        missing.status_code = 404
        self.apps.update.side_effect = [missing, Mock(data=Mock(id='existing'))]
        self.apps.create.side_effect = RuntimeError('10015 already in use')
        self.apps.list.return_value = [
            SimpleNamespace(id='other', friendly_name=self.app.name + ' copy'),
            SimpleNamespace(id='existing', friendly_name=self.app.name,
                            voice_url='https://odoo.example.test/telnyx/webhook/texml/1')]
        self.app.update_telnyx_app(self.client)
        self.assertEqual(self.app.sid, 'existing')
        self.assertEqual([c.args for c in self.apps.update.call_args_list], [('route-app',), ('existing',)])
        params = self.apps.update.call_args.kwargs
        self.assertEqual(params['voice_url'], f'https://odoo.example.test/telnyx/webhook/texml/{self.app.id}')
        self.assertEqual(params['status_callback'], 'https://odoo.example.test/telnyx/webhook/callstatus')
        self.assertEqual(params['outbound'], {'outbound_voice_profile_id': 'voice-profile'})
        self.apps.delete.assert_not_called()

    def test_same_name_on_another_host_is_not_taken_over(self):
        self.app.sid = False
        self.apps.create.side_effect = RuntimeError('10015 already in use')
        self.apps.list.return_value = [SimpleNamespace(
            id='foreign', friendly_name=self.app.name,
            voice_url='https://other.example.test/telnyx/webhook/texml/1')]
        with self.assertRaisesRegex(ValidationError, 'other.example.test'):
            self.app.update_telnyx_app(self.client)
        self.assertFalse(self.app.sid)
        self.apps.update.assert_not_called()

    def test_same_name_cannot_take_over_a_bound_application(self):
        self.settings.set_param('telnyx_auto_sync', False)
        self.apps.create.side_effect = RuntimeError('10015 already in use')
        self.apps.list.return_value = [SimpleNamespace(id=self.app.sid, friendly_name=self.app.name)]
        apps = self.env['connect.telnyx.texml']
        url = self.app.voice_url
        with self.assertRaises(UserError):
            apps.create({'name': self.app.name, 'code_type': 'texml'})
        self.assertEqual(apps.search([('sid', '=', 'route-app')]), self.app)
        self.assertEqual(self.app.voice_url, url)
        self.apps.update.assert_not_called()
        self.apps.delete.assert_not_called()

    def test_transient_update_errors_do_not_replace_remote_resources(self):
        self.settings.set_param('telnyx_messaging_profile_id', 'sms-existing')
        profiles = self.client.messaging_profiles
        for service, update in (
                (self.apps, lambda: self.app.update_telnyx_app(self.client)),
                (self.connections, lambda: self.domain.update_telnyx_domain(self.client)),
                (profiles, self.settings._ensure_telnyx_messaging_profile)):
            with self.subTest(update=update):
                service.update.side_effect = RuntimeError('503 unavailable')
                with self.assertRaisesRegex(RuntimeError, '503'):
                    update()
                service.create.assert_not_called()
                service.list.assert_not_called()
        self.assertEqual(self.settings.get_param('telnyx_messaging_profile_id'), 'sms-existing')

    def test_known_voice_profile_refreshes_countries_without_patching_carrier(self):
        self.settings.with_context(skip_protected_fields=True).set_param('telnyx_outbound_destinations', 'GB')
        remote = {'id': 'voice-profile', 'whitelisted_destinations': ['GB', 'DE']}
        with patch.object(type(self.settings), '_telnyx_api_request', return_value={'data': remote}) as request:
            self.assertEqual(self.settings._ensure_telnyx_outbound_voice_profile(), 'voice-profile')
            self.settings._check_telnyx_outbound_destinations()
        self.assertTrue(request.called)
        for operation in request.call_args_list:
            self.assertEqual(operation.args[:2], ('GET', 'outbound_voice_profiles/voice-profile'))
        countries = self.settings.get_param('telnyx_outbound_destinations')
        self.assertCountEqual([country.strip() for country in countries.split(',')], ['GB', 'DE'])

    def test_non_geographic_number_is_not_a_destination_country(self):
        self.env['connect.telnyx.outgoing_callerid'].create([
            {'number': '+80012345678', 'friendly_name': 'International toll-free'},
            {'number': '+48221230059', 'friendly_name': 'Warsaw'}])
        regions = self.settings._telnyx_local_regions()
        self.assertIn('PL', regions)
        self.assertNotIn('001', regions)

    def test_existing_profile_keeps_destination_restrictions(self):
        self.settings.set_param('telnyx_messaging_profile_id', 'sms-existing')
        for _ in range(2):
            self.settings._ensure_telnyx_messaging_profile()
        for call in self.client.messaging_profiles.update.call_args_list:
            self.assertNotIn('whitelisted_destinations', call.kwargs)

    def test_messaging_webhook_retries_only_with_current_profile_destinations(self):
        self.settings.set_param('telnyx_messaging_profile_id', 'existing')
        profiles = self.client.messaging_profiles
        required = RuntimeError('Missing whitelisted destinations')
        required.status_code = 400
        required.body = {'errors': [{'code': '40331'}]}
        profiles.update.side_effect = [required, None]
        profiles.retrieve.return_value.data = SimpleNamespace(
            id='existing', webhook_url='https://old.example.test', whitelisted_destinations=['GB', 'IE'])
        self.assertEqual(self.settings._ensure_telnyx_messaging_profile(), 'existing')
        url = 'https://odoo.example.test/telnyx/webhook/message'
        self.assertEqual(profiles.mock_calls, [
            call.update('existing', webhook_url=url), call.retrieve('existing'),
            call.update('existing', webhook_url=url, whitelisted_destinations=['GB', 'IE'])])

    def test_missing_messaging_destinations_never_grant_worldwide_access(self):
        self.settings.set_param('telnyx_messaging_profile_id', 'existing')
        profiles = self.client.messaging_profiles
        required = RuntimeError('Missing whitelisted destinations')
        required.status_code = 400
        required.body = {'errors': [{'code': '40331'}]}
        profiles.update.side_effect = required
        current = SimpleNamespace(id='existing', webhook_url=None, whitelisted_destinations=[])
        profiles.retrieve.return_value.data = current
        with self.assertRaisesRegex(ValidationError, 'allowed destinations'):
            self.settings._ensure_telnyx_messaging_profile()
        current.ai_assistant_id = 'assistant'
        with self.assertRaisesRegex(ValidationError, 'profile changed'):
            self.settings._ensure_telnyx_messaging_profile()
        self.assertEqual(profiles.update.call_count, 2)
        profiles.create.assert_not_called()

    def test_messaging_profile_error_quoting_404_does_not_create_another(self):
        self.settings.set_param('telnyx_messaging_profile_id', 'kept')
        profiles = self.client.messaging_profiles
        denied = RuntimeError('403 request 404123')
        denied.status_code = 403
        profiles.update.side_effect = denied
        with self.assertRaisesRegex(RuntimeError, '403'):
            self.settings._ensure_telnyx_messaging_profile()
        self.assertEqual(self.settings.get_param('telnyx_messaging_profile_id'), 'kept')
        profiles.create.assert_not_called()

    def test_deleted_messaging_profile_reuses_connect_profile_only(self):
        self.settings.set_param('telnyx_messaging_profile_id', 'gone')
        profiles = self.client.messaging_profiles
        profiles.update.side_effect = [RuntimeError('404'), None]
        profiles.list.return_value = [
            SimpleNamespace(id='other', name='Company SMS'),
            SimpleNamespace(id='owned', name='Odoo Connect')]
        self.assertEqual(self.settings._ensure_telnyx_messaging_profile(), 'owned')
        self.assertEqual(self.settings.get_param('telnyx_messaging_profile_id'), 'owned')
        self.assertEqual([c.args for c in profiles.update.call_args_list], [('gone',), ('owned',)])
        self.assertEqual(profiles.update.call_args.kwargs['webhook_url'],
                         'https://odoo.example.test/telnyx/webhook/message')
        profiles.create.assert_not_called()

    def test_batch_caller_ids_validate_every_number_and_preserve_explicit_default(self):
        numbers = self.env['connect.telnyx.outgoing_callerid']
        first, second = numbers.create([
            {'number': '+12025550180', 'friendly_name': 'Desk', 'is_default': True},
            {'number': '+12025550181', 'friendly_name': 'Sales'},
        ])
        self.assertTrue(first.is_default)
        second.is_default = True
        first.friendly_name = 'New desk'
        self.assertEqual(numbers.search([('is_default', '=', True)]), second)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            numbers.create([
                {'number': '+12025550182', 'friendly_name': 'Support'},
                {'number': '+1 202 555 0183', 'friendly_name': 'Invalid'},
            ])
        self.assertFalse(numbers.search([('number', '=', '+12025550182')]))
        self.assertTrue(second.is_default)

    def test_duplicate_application_does_not_share_the_extension(self):
        app = self.env['connect.telnyx.texml'].with_context(install_mode=True).create({'name': 'Lobby'})
        exten = self.env['connect.telnyx.exten'].create({'number': '7392', 'dst': '%s,%s' % (app._name, app.id)})
        self.assertEqual(app.exten, exten)
        self.assertFalse(app.copy({'name': 'Lobby copy'}).exten)
        self.assertEqual(exten.dst, app)
