from odoo.addons.connect.compat import has_access
from odoo.addons.connect.system_parameters import set_system_param
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from ..models.twilio_api import refused
from .common import response
from .voice_profile_http import ProfileCommon


@tagged('at_install', '-post_install')
class TestVoiceConfiguration(ProfileCommon):
    def test_admin_only_and_confirmed_review(self):
        profile = self._profile('Recording')
        for user in (self.owner, self.env.ref('connect.user_connect_webhook')):
            for operation in ('read', 'create', 'write', 'unlink'):
                self.assertFalse(has_access(self.profiles.with_user(user), operation))
            with self.assertRaises(AccessError):
                profile.with_user(user).action_list()
        profile.change_note = 'Reviewed 87'
        profile.action_review()
        self.assertIn('callRecordingStatusCallback', profile.review_preview)
        with self.assertRaises(UserError):
            profile.action_publish()
        self.settings.twilio_publish_voice_profiles = False
        self.assertFalse(profile.can_publish)
        with self.assertRaises(AccessError):
            profile.with_context(twilio_review_revision=profile.review_revision).action_publish()
        with self.assertRaises(AccessError):
            profile.write({'state': 'ready'})
        profile.description = 'Another plan'
        self.assertFalse(profile.review_revision)
        self.assertTrue(all(i[0] == 'GET' for i in self.service.requests))

    def test_empty_remote_description_matches_an_unset_one(self):
        from ..models.voice_configuration_values import compatible_payload
        intent = {'displayName': 'cards', 'fields': ['PAN'], 'categories': []}
        for description, expected in ((None, True), ('', True), ('Other', False)):
            with self.subTest(description=description):
                self.assertEqual(compatible_payload(dict(intent, description=description), intent), expected)

    def test_profile_and_account_defaults_omit_explicit_recording_arguments(self):
        explicit = self.settings._twilio_capture_options()
        self.assertIn('recording_status_callback', explicit)
        for kind in ('Recording', 'Account'):
            profile = self._save(self._profile(kind))
            self.assertEqual(profile.state, 'ready')
            profile.action_refresh()
            self.assertTrue(profile.remote_checked)
            profile.trim = True
            self._save(profile)
            self.assertEqual(profile.state, 'ready')
            self.settings.twilio_capture_profile_id = profile
            options = self.settings._twilio_capture_options()
            self.assertEqual(options, {'recording_configuration_id': profile.remote_id} if kind == 'Recording' else {})
            with self.assertRaises(UserError):
                profile.track = 'inbound'
            with self.assertRaises(UserError):
                self._save(profile, 'delete')
            self.settings.twilio_capture_profile_id = False
            self._save(profile, 'delete')
            self.assertEqual(profile.state, 'removed')

    def test_recording_create_on_live_call_only_specifies_profile(self):
        profile = self._save(self._profile('Recording'))
        self.settings.twilio_capture_profile_id = profile
        self.http.side_effect = [response(dict(self.audio, status='in-progress'), 201)]
        self.env['connect.channel'].with_user(self.owner).start_softphone_recording({
            'provider': 'twilio', 'channel_sid': self.leg_sid})
        self.assertEqual(self.http.call_args.kwargs['data'], {'RecordingConfigurationId': profile.remote_id})

    def test_transcription_processing_dependencies_and_guard(self):
        processor = self._save(self._profile('Transcription', speech_model='nova-2', language='multi',
                                             conversation_configuration='conv_configuration_example'))
        processor.action_refresh()
        processor.speech_model = 'chirp_2'
        with self.assertRaises(ValidationError):
            self._save(processor)
        processor.language = 'de-DE'
        self._save(processor)
        redactor = self._save(self._profile('Redaction', redaction_fields='NAME PHONE_NUMBER'))
        profile = self._profile('Recording', batch_id=processor.id, redaction_id=redactor.id)
        with self.assertRaises(ValidationError):
            self._save(profile)
        self.settings.write({'twilio_batch_mode': 'expect', 'twilio_require_redaction': True})
        self._save(profile)
        self.assertEqual(profile.state, 'ready')
        payload = self.service.requests[-1][2]['configuration']
        self.assertEqual(payload['features'][0]['featureId'], processor.remote_id)
        self.assertEqual(payload['mediaTransformations'][0]['mediaTransformationId'], redactor.remote_id)
        with self.assertRaises(UserError):
            self._save(processor, 'delete')
        self._save(profile, 'delete')
        self._save(processor, 'delete')
        self.assertEqual(processor.state, 'removed')

    def test_labels_and_unset_options_in_the_response_stay_compatible(self):
        self.service.verbose = True
        self.settings.write({'twilio_batch_mode': 'expect', 'twilio_require_redaction': True})
        processor = self._save(self._profile('Transcription', speech_model='twilio_managed'))
        redactor = self._save(self._profile('Redaction', redaction_fields='NAME'))
        profile = self._save(self._profile('Recording', batch_id=processor.id, redaction_id=redactor.id))
        self.assertEqual((processor.state, profile.state), ('ready', 'ready'))
        profile.action_refresh()
        self.assertEqual((profile.state, profile.batch_id, profile.redaction_id), ('ready', processor, redactor))
        self.assertEqual(self._save(self._profile('Account')).state, 'ready')

    def test_redaction_etag_and_listing(self):
        profile = self._save(self._profile('Redaction', redaction_fields='NAME'))
        self.assertEqual(profile.remote_version, 1)
        profile.action_refresh()
        self.service.next_page = True
        profile.action_list()
        self.assertIn(profile.remote_id, profile.catalog)
        self.assertEqual(self.service.requests[-1][3]['pageToken'], 'second')
        profile.redaction_categories = 'PAYMENT_CARD_DATA'
        self._save(profile, 'patch')
        self.assertEqual(self.service.requests[-1][4]['If-Match'], '"1"')
        self.assertEqual(set(self.service.requests[-1][2]), {'categories', 'fields'})
        self.assertEqual(profile.remote_version, 2)
        profile.description = 'Protect customer contacts'
        self._save(profile)
        self.assertEqual(profile.remote_version, 3)
        self._save(profile, 'delete')
        self.assertEqual(self.service.requests[-1][4]['If-Match'], '"3"')
        self.assertEqual(profile.state, 'removed')

    def test_client_beta_and_default(self):
        profile = self._profile('Client', notification_url='https://pbx.example.org/notify')
        self.settings.twilio_client_configurations = False
        with self.assertRaises(AccessError):
            self._save(profile)
        self.settings.twilio_client_configurations = True
        self._save(profile)
        self.assertEqual(profile.state, 'ready')
        profile.action_refresh()
        profile.notification_url = 'https://pbx.example.org/new'
        self._save(profile)
        self._save(profile, 'assign')
        self.assertEqual(profile.current_default, profile.remote_id)
        with self.assertRaises(UserError):
            self._save(profile, 'delete')
        self._save(profile, 'clear')
        self.assertFalse(profile.current_default)
        self._save(profile, 'delete')
        self.assertEqual(profile.state, 'removed')

    def test_catalog_paging_and_access(self):
        for kind in ('Recording', 'Transcription', 'Client'):
            item = self._save(self._profile(kind, notification_url='https://notify.example.org/voice'))
            self.service.next_page = True
            item.action_list()
            self.assertIn(item.remote_id, item.catalog)
            self.assertEqual(self.service.requests[-1][3], {'pageSize': 50, 'pageToken': 'second'})

    def test_remote_change_blocks_publication_and_foreign_callbacks_are_not_replaced(self):
        item = self._save(self._profile('Recording'))
        item.change_note = 'Checked today'
        item.action_review()
        remote = self.service.items[item.kind, item.remote_id]
        remote['configuration']['conferenceRecordingStatusCallback'] = {'url': 'https://other.example.org/path'}
        with self.assertRaises(UserError):
            item.with_context(twilio_review_revision=item.review_revision).action_publish()
        item.action_refresh()
        self.assertEqual(item.state, 'external')
        with self.assertRaises(UserError):
            item.action_review()
        self.assertNotIn('other.example.org', item.review_preview or '')

    def test_lost_delete_confirmation_reconciles_without_resubmitting(self):
        item = self._save(self._profile('Recording'))
        self.service.after_delete = True
        self._save(item, 'delete')
        self.assertEqual(item.state, 'uncertain')
        self.assertTrue(item.remote_id)
        self.http.side_effect = [response({'code': 20403}, 404)]
        with self.assertRaises(UserError):
            item.action_refresh()
        self.assertEqual(item.state, 'uncertain')
        self.http.side_effect = self.service
        item.action_refresh()
        self.assertEqual(item.state, 'removed')
        self.assertEqual(sum(m == 'DELETE' for m, *_ in self.service.requests), 1)

    def test_rejected_publication_keeps_the_draft(self):
        self.service.reject = (400, 20001)
        for kind, values in (('Recording', {}), ('Redaction', {'redaction_fields': 'NAME'})):
            item = self._profile(kind, **values)
            with self.assertRaisesRegex(UserError, 'rejected the change') as error:
                self._save(item)
            self.assertNotIn('private', str(error.exception))
            self.assertEqual(item.state, 'draft')
        self.service.reject = (503, 20503)
        self._save(item)
        self.assertEqual(item.state, 'uncertain')

    def test_version_conflict_is_a_rejection(self):
        item = self._save(self._profile('Redaction', redaction_fields='NAME'))
        item.redaction_categories = 'PAYMENT_CARD_DATA'
        self.service.reject = (412, 20412)
        with self.assertRaisesRegex(UserError, r'rejected the change \(412\)'):
            self._save(item, 'patch')
        self.assertEqual(item.state, 'edited')

    def test_refused_readback_does_not_hide_an_accepted_default(self):
        item = self._save(self._profile('Client', notification_url='https://pbx.example.org/notify'))
        self.service.default_busy = True
        self._save(item, 'assign')
        self.assertEqual(self.service.default, item.remote_id)
        self.assertEqual(item.state, 'uncertain')

    def test_only_a_numeric_client_error_is_a_refusal(self):
        for status, expected in ((400, True), (429, True), (404, False), (408, False), (409, False),
                                 (500, False), (None, False), ('400', False)):
            with self.subTest(status=status):
                self.assertEqual(refused(status), expected)

    def test_origin_change_is_published_from_a_profile_that_was_not_reloaded(self):
        item = self._save(self._profile('Recording'))
        set_system_param(self.env, 'connect.api_url', 'https://moved.example.org/')
        self.settings.invalidate_model(['api_url'])
        self._save(item)
        self.assertEqual(item.state, 'ready')
        remote = self.service.items[item.kind, item.remote_id]
        self.assertIn('moved.example.org', str(remote['configuration']))

    def test_timeout_blocks_duplicate_creation(self):
        item = self._profile('Recording')
        self.service.after_post = True
        self._save(item)
        self.assertEqual(item.state, 'uncertain')
        with self.assertRaises(UserError):
            item.action_review()
        item.action_refresh()
        self.assertEqual(item.state, 'ready')
        self.assertEqual(sum(m == 'POST' for m, *_ in self.service.requests), 1)
