from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from odoo.addons.connect.compat import has_access
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxAnalysis(TelnyxTestCommon):
    words = 'Please call our office tomorrow morning to confirm the order.'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo().search([], limit=1)
        cls.settings.write({
            'transcript_calls': True, 'openai_api_key': 'test-only',
            'delete_recording_after_transcription': False, 'register_summary': True,
            'telnyx_analysis_mode': 'legacy', 'telnyx_private_analysis': False,
            'telnyx_archive_enabled': False, 'telnyx_archive_cleanup': False,
        })
        cls.rec = cls.env['connect.recording']
        cls.rec.search([('transcription_pending', '=', True)]).transcription_pending = False
        cls.actor = cls._create_connect_user('analysis_owner').user
        cls.other = cls._create_connect_user('analysis_other').user
        for user in (cls.actor, cls.other):
            cls._grant_group(user, 'connect.group_user')
        cls.partner = cls.env['res.partner'].create({'name': 'Analysis contact'})
        cls.call = cls.env['connect.call'].create({
            'status': 'completed', 'direction': 'incoming', 'answered_user': cls.actor.id,
            'partner': cls.partner.id, 'telnyx_logged': True,
        })
        cls.channel = cls.env['connect.channel'].create({
            'call': cls.call.id, 'sid': 'v3:private-analysis', 'status': 'completed',
            'technical_direction': 'inbound', 'called_user': cls.actor.id,
        })

    def setUp(self):
        super().setUp()
        self.ai = MagicMock()
        self.get_client = self.startPatcher(
            patch.object(type(self.settings), 'get_openai_client', return_value=self.ai))
        self.startPatcher(patch.object(self.env.cr, 'commit'))
        self.stt = self.ai.audio.transcriptions.create
        self.stt.return_value = SimpleNamespace(
            duration=30, segments=[SimpleNamespace(start=2, text=self.words)])
        self.gpt = self.ai.chat.completions.create
        self.gpt.return_value.choices[0].message.content = 'Order confirmed.'

    def audio(self, **vals):
        return self.rec.create(dict({
            'call': self.call.id, 'channel': self.channel.id,
            'telnyx_recording_id': 'example-recording', 'called_user': self.actor.id,
            'recording_attachment': b'YXVkaW8=', 'recording_filename': 'audio.wav',
        }, **vals))

    def test_company_boundary_and_snapshot_apply_before_first_create(self):
        company = self.env['res.company'].create({'name': 'Private analysis company'})
        self.settings.with_company(company).write({
            'telnyx_private_analysis': True, 'telnyx_analysis_mode': 'off'})
        self.call.routing_company_id = company
        public_call = self.env['connect.call'].create({'direction': 'incoming', 'status': 'completed'})
        private, public = self.rec.create([
            {'call': self.call.id, 'source': 'telnyx-ai', 'summary': 'Private insight',
             'transcript': self.words},
            {'call': public_call.id, 'source': 'telnyx-ai', 'summary': 'Shared insight'},
        ])
        self.assertTrue(private.telnyx_analysis_restricted)
        self.assertFalse(public.telnyx_analysis_restricted)
        self.assertIn('Shared insight', public_call.summary)
        self.assertFalse(self.call.summary)
        self.assertFalse(self.call.transcript)
        self.assertFalse(self.audio().transcription_pending)
        self.settings.with_company(company).telnyx_private_analysis = False
        private.summary = 'Private update'
        self.assertFalse(self.call.summary)
        self.assertFalse(self.partner.message_ids.filtered(lambda m: 'Private' in (m.body or '')))
        with self.assertRaises(AccessError):
            private.write({'telnyx_analysis_restricted': False})
        with self.assertRaises(UserError):
            private.copy()
        private.unlink()
        self.assertFalse(self.call.transcript)
        self.assertFalse(self.call.summary)

    def test_private_result_does_not_obscure_a_public_sibling(self):
        public = self.audio()
        self.settings.telnyx_private_analysis = True
        private = self.audio(telnyx_recording_id='other', transcript=self.words, summary='Private')
        public.write({'summary': 'Shared', 'transcript': 'Public transcript'})
        self.assertIn('Shared', self.call.summary)
        self.assertEqual(self.call.transcript, 'Public transcript')
        self.assertIn('Private', private.with_user(self.actor).summary)
        self.assertFalse(has_access(private.with_user(self.other), 'read'))
        with self.assertRaises(AccessError):
            private.with_user(self.actor).read(['transcription_token'])

    def test_manual_request_one_retry_for_summary_only(self):
        self.settings.write({'telnyx_analysis_mode': 'manual', 'telnyx_private_analysis': True,
                             'delete_recording_after_transcription': True})
        rec = self.audio()
        self.assertFalse(rec.transcription_pending)
        with self.assertRaises(AccessError):
            rec.with_user(self.actor).action_telnyx_request_analysis()
        with self.assertRaises(UserError):
            rec.get_transcript()
        self.assertEqual(rec.telnyx_analysis_state, 'transcribe')
        rec.action_telnyx_request_analysis()
        with self.assertRaises(UserError):
            rec.action_telnyx_request_analysis()
        self.gpt.side_effect = ValueError('https://invalid.example/?secret=private')
        self.rec._cron_transcribe_recordings()
        self.assertEqual(rec.telnyx_analysis_state, 'retry')
        self.assertFalse(rec.telnyx_analysis_requested)
        self.assertNotIn('secret', rec.transcription_error)
        self.assertIn(self.words, rec.transcript)
        self.assertTrue(rec.recording_attachment)
        self.assertFalse(self.call.transcript)
        self.assertFalse(self.call.summary)
        self.gpt.side_effect = None
        rec.action_telnyx_request_analysis()
        self.rec._cron_transcribe_recordings()
        self.stt.assert_called_once()
        self.assertEqual(self.gpt.call_count, 2)
        self.assertEqual(rec.transcription_price, '0.003')
        self.assertIn('Order confirmed.', rec.summary)
        self.assertTrue(rec.telnyx_media_purged)
        self.assertFalse(rec.recording_attachment)
        self.assertFalse(self.call.transcript)
        self.assertFalse(self.call.summary)
        self.assertEqual(rec.telnyx_analysis_state, 'done')
        self.assertFalse(rec.telnyx_analysis_requested)
        with self.assertRaises(UserError):
            rec.action_telnyx_request_analysis()

    def test_cancel_automatic_and_manual_jobs_after_policy_change(self):
        rec = self.audio()
        self.assertTrue(rec.transcription_pending)
        self.settings.telnyx_analysis_mode = 'manual'
        self.rec._cron_transcribe_recordings()
        self.assertFalse(rec.transcription_pending)
        rec.action_telnyx_request_analysis()
        self.settings.telnyx_analysis_mode = 'off'
        self.rec._cron_transcribe_recordings()
        self.assertFalse(rec.transcription_pending)
        self.assertFalse(rec.telnyx_analysis_requested)
        with self.assertRaises(UserError):
            rec.get_transcript()
        with self.assertRaises(UserError):
            rec.transcribe_recording('test', 'summary')
        with self.assertRaises(UserError):
            rec.action_telnyx_request_analysis()
        self.get_client.assert_not_called()

    def test_public_transcript_retains_the_callback_key_after_cleanup(self):
        self.settings.write({'telnyx_private_analysis': False, 'delete_recording_after_transcription': True})
        params = {'CallSid': self.channel.sid, 'RecordingSid': 'public-replay', 'RecordingDuration': '8'}
        self.rec._on_telnyx_recording_status(params)
        domain = [('telnyx_recording_id', '=', 'public-replay')]
        rec = self.rec.search(domain)
        rec.update_transcript({'transcript': self.words})
        self.rec._on_telnyx_recording_status(params)
        self.assertEqual(self.rec.search(domain), rec)
        self.assertTrue(rec.telnyx_media_purged)
        self.assertFalse(rec.media_url or rec.transcription_pending)
        self.assertIn(self.words, self.call.transcript)

    def test_purged_callback_cannot_reattach_media(self):
        self.settings.write({'telnyx_private_analysis': True, 'delete_recording_after_transcription': True})
        params = {'CallSid': self.channel.sid, 'RecordingSid': 'private-replay', 'RecordingDuration': '7'}
        self.rec._on_telnyx_recording_status(params)
        rec = self.rec.search([('telnyx_recording_id', '=', 'private-replay')])
        self.assertTrue(rec.media_url)
        self.assertFalse(rec.telnyx_archive_state)
        rec.update_transcript({'transcript': self.words, 'summary': 'Confidential'})
        self.assertTrue(rec.telnyx_media_purged)
        self.rec._on_telnyx_recording_status(params)
        with patch.object(type(self.settings), '_telnyx_api_request') as api:
            rec.telnyx_attach_ai_audio(self.channel.sid)
            api.assert_not_called()
        self.assertFalse(rec.media_url)
        self.assertFalse(rec.recording_widget)
        self.assertFalse(rec.transcription_pending)
        self.assertFalse(self.call.summary)
        self.assertIn('Confidential', rec.summary)

    def test_assistant_import_when_processing_disabled(self):
        self.settings.write({'telnyx_private_analysis': True, 'telnyx_analysis_mode': 'off'})
        conversation = {'id': 'private-example'}
        self.call.telnyx_ai_conversation_id = conversation['id']
        with patch.object(type(self.settings), '_telnyx_api_request',
                          return_value={'data': [{'role': 'user', 'text': self.words}]}):
            rec = self.call._telnyx_sync_ai_conversation(conversation, summary='')
            self.assertFalse(rec.transcription_pending)
            self.call._telnyx_sync_ai_conversation(conversation, summary='Remote insight')
        self.assertIn('Remote insight', rec.summary)
        self.assertIn(self.words, rec.transcript)
        self.assertFalse(self.call.summary)
        self.assertFalse(self.call.transcript)
        self.get_client.assert_not_called()

    def test_existing_insight_wins_during_retry(self):
        rec = self.audio(source='telnyx-ai', transcript=self.words)
        rec.action_telnyx_request_analysis()

        def during_summary(*args, **kwargs):
            rec.write({'summary': 'Provider insight', 'transcription_pending': False})
            return {'summary': 'Local summary'}

        with patch.object(type(rec), 'make_summary', side_effect=during_summary):
            self.rec._cron_transcribe_recordings()
        self.assertIn('Provider insight', rec.summary)
        self.assertIn('Provider insight', self.call.summary)
        self.stt.assert_not_called()

    def test_other_provider_uses_core_preferences(self):
        self.settings.write({'telnyx_analysis_mode': 'off', 'telnyx_private_analysis': True})
        rec = self.audio(telnyx_recording_id=False, source='other')
        self.assertTrue(rec.transcription_pending)
        self.assertFalse(rec.telnyx_analysis_state)
        self.rec._cron_transcribe_recordings()
        self.stt.assert_called_once()
        self.assertIn(self.words, self.call.transcript)
        self.assertIn('Order confirmed.', self.call.summary)

    def test_restored_or_neutralized_copy_cannot_process_old_jobs(self):
        queued = self.audio()
        self.assertTrue(queued.transcription_pending)
        config = self.env['ir.config_parameter'].sudo()
        config.set_param('connect.api_url', 'https://restored.example.test')
        self.rec._cron_transcribe_recordings()
        self.assertFalse(queued.transcription_pending)
        self.assertEqual(queued.telnyx_analysis_state, 'off')
        config.set_param('connect.api_url', 'https://odoo.example.test/')
        config.set_param('database.is_neutralized', True)
        self.assertFalse(self.audio().transcription_pending)
        self.get_client.assert_not_called()
