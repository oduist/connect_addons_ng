import base64
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged

from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestAccountChange(TelnyxTestCommon):
    key = 'new-test-key'
    public = base64.b64encode(bytes(range(32))).decode()

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo().search([], limit=1)
        cls.settings.with_context(skip_protected_fields=True).write({
            'telnyx_api_key': 'old-test-key', 'telnyx_account_sid': 'old',
            'telnyx_outbound_voice_profile_id': 'old-voice',
            'telnyx_messaging_profile_id': 'old-msg',
        })
        admin = new_test_user(cls.env, login='switch-admin',
                              groups='base.group_user,connect.group_admin')
        cls.wizard = cls.settings.with_user(admin)
        cls.remote = cls.env['connect.recording'].with_context(skip_transcription=True).create({
            'telnyx_recording_id': 'archive-test', 'media_url': 'https://example.test/old',
        })
        cls.voicemail = cls.env['connect.call'].create({
            'caller': '+15550000005', 'called': '+15550000006', 'direction': 'incoming',
            'status': 'completed', 'telnyx_voicemail_recording_id': 'archive-voicemail',
            'voicemail_url': 'https://example.test/voicemail',
        })

    def _mock(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def setUp(self):
        super().setUp()
        self.client = MagicMock()
        self.inventory = [SimpleNamespace(
            id='new-id', phone_number='+15550000001', customer_reference='Test')]
        self.client.phone_numbers.list.return_value = self.inventory
        self._mock(patch('odoo.addons.connect_telnyx.wizard.account_change.Telnyx',
                         return_value=self.client))
        self._mock(patch.object(type(self.settings), 'get_telnyx_client', return_value=self.client))
        self.request = self._mock(patch.object(type(self.settings), '_telnyx_api_request',
                                               return_value={'data': {'organization_id': 'new'}}))
        self.url = self._mock(patch.object(type(self.settings), '_telnyx_get_recording_download_url',
                                          return_value='https://example.test/audio.wav'))
        self.download = self._mock(patch('odoo.addons.connect_telnyx.models.recording.requests.get'))
        self.download.return_value.headers = {'Content-Length': '5'}
        self.download.return_value.iter_content.return_value = [b'AUDIO']

    def change(self, *args, **kwargs):
        return self.wizard.telnyx_change_account(self.key, self.public, *args, **kwargs)

    def test_restricted_to_admins(self):
        other = new_test_user(self.env, login='switch-other')
        with self.assertRaises(AccessError):
            self.wizard.with_user(other).telnyx_change_account(self.key, self.public)
        self.request.assert_not_called()

    def test_invalid_keys_and_read_only_preview(self):
        with self.assertRaises(ValidationError):
            self.wizard.telnyx_change_account(self.key, 'bad')
        self.request.assert_not_called()
        self.client.phone_numbers.list.side_effect = ValueError(self.key)
        with self.assertRaises(ValidationError) as caught:
            self.change()
        self.assertNotIn(self.key, str(caught.exception))
        self.client.phone_numbers.list.side_effect = None
        preview = self.change()
        self.assertTrue(preview['switching'])
        self.assertGreaterEqual(preview['recordings'], 1)
        self.assertNotIn(self.key, str(preview))
        self.assertEqual(self.settings.telnyx_api_key, 'old-test-key')
        self.request.assert_called_with('GET', 'whoami', api_key=self.key)
        self.url.assert_not_called()

    def test_inventory_changed(self):
        preview = self.change()
        self.inventory.clear()
        with self.assertRaisesRegex(ValidationError, 'Test the connection again'):
            self.change(preview)
        self.assertEqual(self.settings.telnyx_account_sid, 'old')
        self.url.assert_not_called()

    def test_failed_backup_stops_switch(self):
        self.download.return_value.iter_content.return_value = [b'cut']
        with self.assertRaisesRegex(ValidationError, 'Could not save recording'):
            self.change(self.change(), confirmed=True)
        self.assertEqual(self.settings.telnyx_api_key, 'old-test-key')
        self.assertEqual(self.domain.sid, 'connection-test')
        self.assertTrue(self.remote.media_url)

    def test_voicemail_failure_rolls_back_call_recording_copy(self):
        self.url.side_effect = lambda sid: '' if sid == 'archive-voicemail' else 'https://example.test/audio.wav'
        with self.assertRaisesRegex(ValidationError, 'voicemail'):
            self.change(self.change(), confirmed=True)
        self.assertFalse(self.remote.recording_attachment)
        self.assertTrue(self.remote.media_url)
        self.assertTrue(self.voicemail.voicemail_url)
        self.assertTrue(self.domain.exists())

    def test_sync_failure_restores_settings_and_audio(self):
        self.settings.set_param('telnyx_auto_sync', True)
        app = self.env.ref('connect_telnyx.number_route_call')
        with patch.object(type(self.settings), '_sync_telnyx_account', side_effect=ValueError(self.key)):
            with self.assertRaisesRegex(ValidationError, 'sync failed') as caught:
                self.change(self.change(), confirmed=True)
        self.assertNotIn(self.key, str(caught.exception))
        self.download.assert_called()
        self.assertTrue(self.settings.telnyx_auto_sync)
        self.assertEqual(self.env.ref('connect_telnyx.number_route_call'), app)
        self.assertTrue(app.exists())
        self.assertEqual(self.settings.telnyx_account_sid, 'old')
        self.assertEqual(self.settings.telnyx_outbound_voice_profile_id, 'old-voice')
        self.assertEqual(self.domain.sid, 'connection-test')
        self.assertFalse(self.remote.recording_attachment)
        self.assertTrue(self.remote.media_url)

    def test_key_rotation_skips_reset(self):
        self.request.return_value = {'data': {'organization_id': 'old'}}
        preview = self.change()
        self.assertFalse(preview['switching'])
        with patch.object(type(self.settings), '_sync_telnyx_account', return_value=[]) as sync:
            self.change(preview)
        sync.assert_called_once()
        self.assertEqual(self.settings.telnyx_api_key, self.key)
        self.assertEqual(self.settings.telnyx_public_key, self.public)
        self.assertEqual(self.settings.telnyx_outbound_voice_profile_id, 'old-voice')
        self.assertEqual(self.domain.sid, 'connection-test')
        self.assertTrue(self.remote.media_url)
        self.url.assert_not_called()

    def test_wizard_sync_archives_a_ported_number_even_for_key_rotation(self):
        numbers = self.env['connect.telnyx.number'].with_context(telnyx_switch_account=True)
        ported = numbers.create({'phone_number': '+15550000003', 'sid': 'old-ported',
                                 'destination': 'texml', 'texml': self.domain.application.id})
        numbers._sync_numbers([])
        self.assertTrue(ported.exists())
        self.assertFalse(ported.active)
        self.assertFalse(ported.sid)
        self.assertEqual(ported.texml, self.domain.application)

    def test_switch_requires_explicit_confirmation(self):
        preview = self.change()
        for value in (False, None, 'true', 1):
            with self.assertRaisesRegex(ValidationError, r'Are you sure\?'):
                self.change(preview, confirmed=value)
        with self.assertRaisesRegex(ValidationError, r'Are you sure\?'):
            self.change(preview)
        self.url.assert_not_called()
        self.assertTrue(self.domain.exists())
        self.assertEqual(self.settings.telnyx_api_key, 'old-test-key')

    def test_changed_setup_invalidates_confirmation(self):
        preview = self.change()
        self.env['connect.telnyx.callflow'].create({'name': 'After preview'})
        with self.assertRaisesRegex(ValidationError, 'Test the connection again'):
            self.change(preview, confirmed=True)
        self.url.assert_not_called()
        self.assertTrue(self.domain.exists())

    def test_manual_archive_is_not_duplicated_by_sync(self):
        numbers = self.env['connect.telnyx.number'].with_context(active_test=False)
        archived = numbers.create({'phone_number': self.inventory[0].phone_number,
                                   'sid': 'new-id', 'active': False})
        numbers._sync_numbers(self.inventory)
        self.assertEqual(numbers.search([('sid', '=', 'new-id')]), archived)
        self.assertFalse(archived.active)

    def test_switch_erases_only_account_setup_and_syncs_from_scratch(self):
        user = self._create_web_phone_user(
            'switch-phone', telnyx_client_credential_sid='old-user',
            telnyx_sip_enabled=True, telnyx_sip_credential_sid='old-sip',
            telnyx_sip_username='old-sip-user', telnyx_sip_password='old-password',
            originate_provider='telnyx', message_provider='telnyx')
        extension = self.env['connect.telnyx.exten'].create({
            'model': 'connect.user', 'res_id': user.id, 'number': '998765',
        })
        flow = self.env['connect.telnyx.callflow'].create({'name': 'Old flow'})
        choice = self.env['connect.telnyx.callflow_choice'].create({
            'callflow': flow.id, 'exten': extension.id, 'choice_digits': '1',
        })
        assistant = self.env['connect.telnyx.ai_assistant'].with_context(
            skip_telnyx_ai_sync=True).create({
                'name': 'Switch Test', 'instructions': 'Take messages', 'sid': 'old-assistant',
                'manager': user.id, 'record_calls': True, 'receptionist_mode': 'personal',
            })
        user.write({'telnyx_unavailable_action': 'ai_assistant', 'telnyx_fallback_assistant': assistant.id})
        self.voicemail.write({'telnyx_ai_assistant': assistant.id, 'telnyx_salesperson_flow': flow.id})
        message = self.env['connect.message'].create({
            'from_number': '+15550000001', 'to_number': '+15550000004', 'body': 'Keep me',
            'status': 'received',
        })
        existing = self.env['connect.recording'].with_context(skip_transcription=True).create({
            'telnyx_recording_id': 'already-local', 'recording_attachment': base64.b64encode(b'LOCAL'),
        })
        sender = self.env['connect.telnyx.whatsapp_sender'].create({'number': '+15550000001'})
        template = self.env['connect.telnyx.whatsapp_template'].create({
            'name': 'switch_sample', 'body': 'Sample', 'telnyx_id': 'old-template',
        })
        agent = self.env['connect.telnyx.rcs_agent'].create({'agent_id': 'old-agent'})
        callerid = self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+15550000002', 'friendly_name': 'Old', 'is_default': True,
        })
        user.write({'telnyx_outgoing_callerid': callerid.id, 'telnyx_whatsapp_sender_id': sender.id})
        app = self.domain.application
        numbers = self.env['connect.telnyx.number']
        matched, missing = numbers.create([{
            'phone_number': '+1555000000' + digit, 'sid': 'old-' + digit,
            'destination': 'user', 'user': user.id,
        } for digit in ('1', '2')])
        missing.active = False
        rule = self.env['connect.telnyx.message_configuration'].create({'number': matched.id})
        self.settings.set_param('telnyx_auto_sync', True)
        self.client.messaging_profiles.create.return_value.data.id = 'new-msg'
        self.client.texml_applications.create.return_value.data.id = 'new-app'
        self.request.side_effect = lambda method, path, **kw: {
            'whoami': {'data': {'organization_id': 'new'}},
            'outbound_voice_profiles': {'data': [{'id': 'new-voice'}]},
            'outbound_voice_profiles/new-voice': {'data': {'whitelisted_destinations': ['US']}},
        }[path]
        for model in ('whatsapp_sender', 'whatsapp_template', 'rcs_agent'):
            self._mock(patch.object(type(self.env['connect.telnyx.' + model]), 'sync'))
        self._mock(patch.object(type(self.settings), '_sync_telnyx_tts_voices', side_effect=ValueError()))
        preview = self.change()
        self.assertIn(missing.phone_number, preview['missing'])
        self.assertGreaterEqual(preview['erase']['number'], 2)
        result = self.change(preview, confirmed=True)
        self.assertIn('Voice catalog', result['warnings'])
        self.assertEqual(result['saved'], preview['recordings'] + preview['voicemails'])
        self.assertEqual(base64.b64decode(self.voicemail.telnyx_voicemail_audio), b'AUDIO')
        self.assertIn('field=telnyx_voicemail_audio', self.voicemail._get_voicemail_src(True))
        self.assertFalse(self.voicemail._get_voicemail_download_url())
        self.assertEqual(base64.b64decode(self.remote.recording_attachment), b'AUDIO')
        self.assertFalse(self.remote.media_url)
        self.assertEqual(self.settings.telnyx_outbound_voice_profile_id, 'new-voice')
        self.assertEqual(self.settings.telnyx_messaging_profile_id, 'new-msg')
        self.assertFalse(self.settings.telnyx_auto_sync)
        self.assertEqual(self.settings.telnyx_account_sid, 'new')
        self.assertEqual(base64.b64decode(existing.recording_attachment), b'LOCAL')
        self.assertEqual(message.body, 'Keep me')
        self.assertTrue(self.voicemail.exists())
        self.assertFalse(self.voicemail.telnyx_ai_assistant)
        self.assertFalse(self.voicemail.telnyx_salesperson_flow)
        for record in (self.domain, app, extension, choice, flow, assistant, sender, template,
                       agent, callerid, matched, missing, rule):
            self.assertFalse(record.exists(), record._name)
        self.assertTrue(user.exists())
        for field in ('telnyx_domain', 'telnyx_exten', 'telnyx_sip_enabled', 'telnyx_client_enabled',
                      'telnyx_sip_password', 'telnyx_client_credential_sid', 'telnyx_fallback_assistant',
                      'telnyx_unavailable_action', 'telnyx_outgoing_callerid', 'telnyx_whatsapp_sender_id',
                      'originate_provider', 'message_provider'):
            self.assertFalse(user[field], field)
        self.assertFalse(self.env['connect.telnyx.user_callflow'].search([('user', '=', user.id)]))
        self.assertEqual(self.env.ref('connect_telnyx.number_route_call').sid, 'new-app')
        self.assertEqual(self.env['connect.telnyx.texml'].search_count([]), 4)
        new = numbers.search([])
        self.assertEqual(new.sid, 'new-id')
        self.assertFalse(new.destination)
        self.assertFalse(new.user)
        self.assertTrue(self.env['connect.telnyx.outgoing_callerid'].search([]).is_default)
        self.client.telephony_credentials.delete.assert_not_called()
        self.client.credential_connections.delete.assert_not_called()
        self.client.credential_connections.create.assert_not_called()
        self.client.texml_applications.delete.assert_not_called()
        self.assertTrue(all(call.args[0] == 'GET' for call in self.request.call_args_list))
