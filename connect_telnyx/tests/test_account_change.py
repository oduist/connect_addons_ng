import base64
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from odoo.exceptions import AccessError, ValidationError
from odoo.tools.binary import BinaryBytes
from odoo.tests import new_test_user, tagged

from ..models.number_order import INTERNAL, LINE, ORDER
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
        self.client.texml_applications.list.return_value = []
        self.catalog = self._mock(patch.object(type(self.settings), '_telnyx_inventory',
                                               side_effect=self._inventory))
        self._mock(patch.object(type(self.settings), 'get_telnyx_client', return_value=self.client))
        self.api_request = self.settings._telnyx_api_request
        self.request = self._mock(patch.object(type(self.settings), '_telnyx_api_request',
                                               return_value={'data': {'organization_id': 'new'}}))
        self.url = self._mock(patch.object(type(self.settings), '_telnyx_get_recording_download_url',
                                          return_value='https://example.test/audio.wav'))
        self.download = self._mock(patch('odoo.addons.connect_telnyx.models.recording.requests.get'))
        self.download.side_effect = AssertionError('Account changes must not download media')

    def _inventory(self, path, **kwargs):
        if path == 'phone_numbers':
            return {item.id: dict(vars(item)) for item in self.inventory}
        if path == 'texml_applications':
            return {item.id: dict(vars(item)) for item in self.client.texml_applications.list()}
        return {}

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
        self.catalog.side_effect = ValueError(self.key)
        with self.assertRaises(ValidationError) as caught:
            self.change()
        self.assertNotIn(self.key, str(caught.exception))
        self.catalog.side_effect = self._inventory
        preview = self.change()
        self.assertTrue(preview['switching'])
        self.assertGreaterEqual(preview['recordings'], 1)
        self.assertNotIn(self.key, str(preview))
        self.assertEqual(self.settings.telnyx_api_key, 'old-test-key')
        self.request.assert_called_with('GET', 'whoami', api_key=self.key)
        self.url.assert_not_called()

    def test_invalid_identity_stops_before_inventory(self):
        for result in ({'data': {'organization_id': 'new'}, 'errors': [{'detail': self.key}]},
                       {'data': {'organization_id': 'new', 'errors': [{'code': 'refused'}]}},
                       {'data': {'organization_id': True}}, {'data': {'user_id': ' '}}):
            self.request.return_value = result
            with self.assertRaisesRegex(ValidationError, 'Cannot verify the new Telnyx account') as caught:
                self.change()
            self.assertNotIn(self.key, str(caught.exception))
        self.catalog.assert_not_called()

    def test_neutralized_installation_cannot_switch(self):
        self.env['ir.config_parameter'].sudo().set_str('database.is_neutralized', 'True')
        with self.assertRaisesRegex(ValidationError, 'neutralized'):
            self.change()
        self.request.assert_not_called()

    def test_modified_or_expired_review_cannot_authorize(self):
        preview = self.change()
        for invalid in (dict(preview, when=0), dict(preview, signature='invalid')):
            with self.assertRaisesRegex(ValidationError, 'Test the connection again'):
                self.change(invalid, confirmed=True)
        self.assertEqual(self.settings.telnyx_account_sid, 'old')

    def test_inventory_changed(self):
        preview = self.change()
        self.inventory.clear()
        with self.assertRaisesRegex(ValidationError, 'Test the connection again'):
            self.change(preview)
        self.assertEqual(self.settings.telnyx_account_sid, 'old')
        self.url.assert_not_called()

    def test_stale_setup_with_key_already_saved_and_empty_account(self):
        self.settings.with_context(skip_protected_fields=True).write({
            'telnyx_api_key': self.key, 'telnyx_account_sid': False,
        })
        self.env['connect.telnyx.number'].create({'phone_number': '+15550000009', 'sid': 'old-number'})
        self.domain.application.sid = 'old-app'
        self.inventory.clear()
        self.client.texml_applications.list.return_value = []
        self.client.texml_applications.create.side_effect = self._create_application
        self.client.messaging_profiles.create.return_value.data.id = 'new-msg'
        self.url.side_effect = AssertionError('The old key is unavailable')

        def request(method, path, **kw):
            if path == 'outbound_voice_profiles/old-voice':
                self.assertEqual(kw.get('api_key'), self.key)
                self.assertTrue(kw.get('allow_missing'))
                return None
            return {
                ('GET', 'whoami'): {'data': {'organization_id': 'new'}},
                ('GET', 'outbound_voice_profiles'): {'data': []},
                ('POST', 'outbound_voice_profiles'): {'data': {'id': 'fresh-profile'}},
                ('GET', 'outbound_voice_profiles/fresh-profile'): {'data': {}},
                ('GET', 'text-to-speech/voices'): {'data': []},
            }[method, path]

        self.request.side_effect = request
        for model in ('whatsapp_sender', 'whatsapp_template', 'rcs_agent'):
            self._mock(patch.object(type(self.env['connect.telnyx.' + model]), 'sync'))
        preview = self.change()
        self.assertTrue(preview['stale_setup'])
        self.assertTrue(preview['switching'])
        self.assertFalse(preview['numbers'])
        with self.assertRaisesRegex(ValidationError, r'Are you sure\?'):
            self.change(preview)
        self.assertTrue(self.domain.exists())
        self.change(preview, confirmed=True)
        self.assertEqual(self.settings.telnyx_outbound_voice_profile_id, 'fresh-profile')
        self.assertFalse(self.domain.exists())
        self.client.texml_applications.update.assert_not_called()
        self.assertEqual(self.client.texml_applications.create.call_count, 4)
        for call in self.client.texml_applications.create.call_args_list:
            self.assertEqual(call.kwargs['outbound']['outbound_voice_profile_id'], 'fresh-profile')
        self.url.assert_not_called()
        self.download.assert_not_called()

    def test_missing_profile_with_matching_app_keeps_routes(self):
        self.domain.application.sid = 'valid-app'
        self.client.texml_applications.list.return_value = [SimpleNamespace(id='valid-app')]
        self.inventory.clear()
        self.request.side_effect = lambda method, path, **kw: (
            {'data': {'organization_id': 'old'}} if path == 'whoami' else None)
        preview = self.change()
        self.assertFalse(preview['switching'])
        self.assertTrue(preview['missing_profile'])
        with patch.object(type(self.settings), '_sync_telnyx_account', return_value=[]):
            self.change(preview)
        self.assertFalse(self.settings.telnyx_outbound_voice_profile_id)
        self.assertTrue(self.domain.exists())
        self.assertEqual(self.domain.application.sid, 'valid-app')
        self.assertTrue(self.remote.media_url)

    def test_only_404_means_missing(self):
        with patch('odoo.addons.connect_telnyx.models.settings.requests.request') as http:
            http.return_value.status_code = 404
            self.assertIsNone(self.api_request('GET', 'outbound_voice_profiles/demo', allow_missing=True))
            with self.assertRaises(ValidationError):
                self.api_request('GET', 'outbound_voice_profiles/demo')
            for status in (403, 500):
                http.return_value.status_code = status
                with self.assertRaises(ValidationError):
                    self.api_request('GET', 'outbound_voice_profiles/demo', allow_missing=True)

    def test_profile_check_error_cannot_trigger_reset(self):
        self.request.side_effect = [{'data': {'organization_id': 'old'}}, ValidationError(self.key)]
        with self.assertRaisesRegex(ValidationError, 'Cannot verify the saved') as caught:
            self.change()
        self.assertNotIn(self.key, str(caught.exception))
        self.assertTrue(self.domain.exists())
        self.assertTrue(self.remote.media_url)

    def test_sync_failure_restores_settings_and_audio(self):
        self.settings.set_param('telnyx_auto_sync', True)
        app = self.env.ref('connect_telnyx.number_route_call')
        with patch.object(type(self.settings), '_sync_telnyx_account', side_effect=ValueError(self.key)):
            with self.assertRaisesRegex(ValidationError, 'sync failed') as caught:
                self.change(self.change(), confirmed=True)
        self.assertNotIn(self.key, str(caught.exception))
        self.download.assert_not_called()
        self.assertTrue(self.settings.telnyx_auto_sync)
        self.assertEqual(self.env.ref('connect_telnyx.number_route_call'), app)
        self.assertTrue(app.exists())
        self.assertEqual(self.settings.telnyx_account_sid, 'old')
        self.assertEqual(self.settings.telnyx_outbound_voice_profile_id, 'old-voice')
        self.assertEqual(self.domain.sid, 'connection-test')
        self.assertFalse(self.remote.recording_attachment)
        self.assertTrue(self.remote.media_url)

    def test_key_rotation_preserves_pending_receipts_only_for_same_installation(self):
        self.request.return_value = {'data': {'organization_id': 'old'}}
        previous = self.settings._telnyx_installation_key()
        delivery = self.env['connect.telnyx.delivery'].sudo()
        row, foreign = delivery.create([{'installation': key, 'sid': key, 'payload': {'id': key}}
                                        for key in (previous, 'foreign')])
        with patch.object(type(self.settings), '_sync_telnyx_account', return_value=[]):
            self.change(self.change())
        self.assertNotEqual(previous, self.settings._telnyx_installation_key())
        self.assertEqual(row.installation, self.settings._telnyx_installation_key())
        self.assertEqual(foreign.installation, 'foreign')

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

    def test_rotate_key_with_document_verification_enabled(self):
        self.env['ir.config_parameter'].sudo().set_str(
            'connect_telnyx.provisioning_binding', self.settings._telnyx_installation_key())
        self.settings.write({
            'telnyx_verify_requests': True, 'telnyx_verify_documents': True,
            'telnyx_verify_profile': '4945ff81-d9f1-44ed-a20d-ecaf7e743a3a',
        })
        self.request.return_value = {'data': {'organization_id': 'old'}}
        with patch.object(type(self.settings), '_sync_telnyx_account', return_value=[]):
            self.change(self.change())
        self.assertEqual(self.settings._telnyx_binding_state(), 'ready')
        self.assertEqual(self.settings.telnyx_api_key, self.key)
        self.assertTrue(self.settings.telnyx_verify_requests)
        self.assertTrue(self.settings.telnyx_verify_documents)
        self.assertFalse(self.settings.telnyx_verify_profile)

    def test_wizard_sync_archives_a_ported_number_even_for_key_rotation(self):
        numbers = self.env['connect.telnyx.number'].with_context(telnyx_switch_account=True)
        app = self.env.ref('connect_telnyx.texml_reject')
        ported = numbers.create({'phone_number': '+15550000003', 'sid': 'old-ported',
                                 'destination': 'texml', 'texml': app.id})
        self.inventory.clear()
        self.env['ir.config_parameter'].sudo().set_str(
            'connect_telnyx.provisioning_binding', self.settings._telnyx_installation_key())
        numbers.sync()
        self.assertTrue(ported.exists())
        self.assertFalse(ported.active)
        self.assertFalse(ported.sid)
        self.assertEqual(ported.texml, app)

    def test_outstanding_port_blocks_account_switch_but_allows_key_rotation(self):
        case = self.env['connect.telnyx.port'].create({'phone': '+15550000046'})
        case._update(account='old', pending='draft')
        with self.assertRaisesRegex(ValidationError, 'outstanding number ports'):
            self.change()
        case._update(carrier_id='port-case', state='draft', pending='submit')
        with self.assertRaisesRegex(ValidationError, 'outstanding number ports'):
            self.change()
        self.request.return_value = {'data': {'organization_id': 'old'}}
        with patch.object(type(self.settings), '_sync_telnyx_account', return_value=[]):
            self.change(self.change())
        self.assertEqual(self.settings.telnyx_api_key, self.key)
        self.assertEqual(case.pending, 'submit')
        self.request.return_value = {'data': {'organization_id': 'new'}}
        case._update(state='in-process', pending=False)
        with self.assertRaisesRegex(ValidationError, 'outstanding number ports'):
            self.change()
        case._update(state='ported')
        self.assertTrue(self.change()['switching'])

    def test_only_settled_partial_orders_allow_switching(self):
        order = self.env[ORDER]._new_order('purchase', 'US', 'local', 2, {})
        order._change(state='partial', next_check=order.quoted_until)
        with self.assertRaisesRegex(ValidationError, 'outstanding number orders'):
            self.change()
        order._change(next_check=False)
        self.assertTrue(self.change()['switching'])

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
        self.env['ir.config_parameter'].sudo().set_str(
            'connect_telnyx.provisioning_binding', self.settings._telnyx_installation_key())
        numbers.with_context(telnyx_switch_account=True, active_test=True).sync()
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
        device = self.env['connect.telnyx.device'].create({'name': 'Desk', 'employee_id': user.id})
        device._change(state='invited', invitation='old-invite')
        flow = self.env['connect.telnyx.callflow'].create({
            'name': 'Old flow', 'silence_action': 'extension', 'silence_exten': extension.id,
            'invalid_exten': extension.id, 'closed_exten': extension.id,
        })
        queue = self.env['connect.telnyx.queue'].create({'name': 'Queue', 'overflow_exten': extension.id})
        group = self.env['connect.telnyx.ring_group'].create({'name': 'Group', 'fallback_exten': extension.id})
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
            'telnyx_recording_id': 'already-local', 'recording_attachment': BinaryBytes(b'LOCAL'),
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
        article = self.env['connect.telnyx.knowledge_article'].create({
            'name': 'Hours?', 'answer': 'Weekdays', 'lang_id': self.env.ref('base.lang_en').id, 'assistant_id': assistant.id,
        })
        profile = self.env['connect.telnyx.ai.messaging'].create({
            'name': 'Support', 'assistant_id': assistant.id, 'profile_sid': 'old-profile', 'whatsapp_id': sender.id,
        })
        order = self.env[ORDER].with_context(telnyx_order_internal=INTERNAL).create({
            'company_id': self.env.company.id, 'reference': 'switch-test', 'mode': 'purchase',
            'country': 'US', 'kind': 'local', 'quantity': 1, 'state': 'submitted',
        })
        line = self.env[LINE].with_context(telnyx_order_internal=INTERNAL).create({
            'order_id': order.id, 'phone': matched.phone_number, 'number_id': matched.id,
            'carrier_status': 'success', 'reserved_phone': matched.phone_number,
        })
        with self.assertRaisesRegex(ValidationError, 'outstanding number orders'):
            self.change()
        order.write({'state': 'succeeded'})
        missing.active = False
        rule = self.env['connect.telnyx.message_configuration'].create({'number': matched.id})
        self.settings.set_param('telnyx_auto_sync', True)
        self.client.messaging_profiles.create.return_value.data.id = 'new-msg'
        self.client.texml_applications.create.side_effect = self._create_application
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
        self.assertEqual(self.settings._telnyx_binding_state(), 'ready')
        self.assertFalse(self.voicemail.telnyx_voicemail_audio)
        self.assertEqual(self.voicemail.telnyx_voicemail_recording_id, 'archive-voicemail')
        self.assertFalse(self.voicemail._get_voicemail_src(True))
        self.assertFalse(self.voicemail._get_voicemail_download_url())
        self.assertTrue(self.remote.exists())
        self.assertEqual(self.remote.telnyx_recording_id, 'archive-test')
        self.assertFalse(self.remote.recording_attachment)
        self.assertFalse(self.remote._get_media_src(True))
        self.assertFalse(self.remote._get_media_download_url())
        self.url.assert_not_called()
        self.download.assert_not_called()
        self.assertEqual(self.settings.telnyx_outbound_voice_profile_id, 'new-voice')
        self.assertEqual(self.settings.telnyx_messaging_profile_id, 'new-msg')
        self.assertFalse(self.settings.telnyx_auto_sync)
        self.assertEqual(self.settings.telnyx_account_sid, 'new')
        self.assertEqual(bytes(existing.recording_attachment), b'LOCAL')
        self.assertEqual(message.body, 'Keep me')
        self.assertTrue(self.voicemail.exists())
        self.assertFalse(self.voicemail.telnyx_ai_assistant)
        self.assertFalse(self.voicemail.telnyx_salesperson_flow)
        for record in (self.domain, app, extension, choice, flow, assistant, sender, template,
                       agent, callerid, matched, missing, rule):
            self.assertFalse(record.exists(), record._name)
        self.assertFalse(article.exists() or profile.exists())
        self.assertEqual(device.state, 'revoked')
        self.assertFalse(device.invitation)
        self.assertFalse(queue.overflow_exten or group.fallback_exten)
        self.assertEqual(line.phone, '+15550000001')
        self.assertFalse(line.number_id)
        self.assertFalse(line.reserved_phone)
        self.assertTrue(user.exists())
        for field in ('telnyx_domain', 'telnyx_exten', 'telnyx_sip_enabled', 'telnyx_client_enabled',
                      'telnyx_sip_password', 'telnyx_client_credential_sid', 'telnyx_fallback_assistant',
                      'telnyx_unavailable_action', 'telnyx_outgoing_callerid', 'telnyx_whatsapp_sender_id',
                      'originate_provider', 'message_provider'):
            self.assertFalse(user[field], field)
        self.assertFalse(self.env['connect.telnyx.user_callflow'].search([('user', '=', user.id)]))
        self.assertEqual(self.env.ref('connect_telnyx.number_route_call').sid, 'restored-app')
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
