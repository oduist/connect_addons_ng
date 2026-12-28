from types import SimpleNamespace
from unittest.mock import patch

import httpx
from elevenlabs import ElevenLabs
from psycopg2.extensions import TransactionRollbackError

from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tools.binary import BinaryBytes

from ..models.recording import _CRON


@tagged('post_install', '-at_install')
class TestSpeech(TransactionCase):
    def setUp(self):
        super().setUp()
        self.settings = self.env['connect.settings'].sudo()._elevenlabs_settings()
        self.voice = self.env['connect.elevenlabs_voice'].create({'name': 'Mock', 'voice_id': 'mock_tts'})
        self.settings.write({
            'elevenlabs_enabled': True, 'elevenlabs_voice': self.voice.id, 'elevenlabs_api_key': 'placeholder',
            'transcript_provider': 'elevenlabs', 'elevenlabs_workspace': False,
            'elevenlabs_stt_model': 'scribe_v3', 'elevenlabs_language': 'en', 'elevenlabs_diarize': True,
            'elevenlabs_speakers': 2, 'elevenlabs_secondary_languages': 'ro, fr',
            'elevenlabs_keyterms': 'Test term\nTest term', 'openai_api_key': False,
        })
        self.recording = self.env['connect.recording'].sudo().with_context(skip_transcription=True).create({
            'recording_attachment': BinaryBytes(b'audio-sample')})
        self.prompts = self.env['connect.elevenlabs_file'].sudo()

    def test_submit_with_real_sdk_and_mock_http(self):
        calls = []

        def speech(request):
            calls.append(request)
            return httpx.Response(200, json={
                'language_code': 'en', 'language_probability': 0.99, 'text': 'Test', 'transcription_id': 'tr_42',
                'words': [{'text': 'Test', 'type': 'word', 'start': 0, 'end': 1.2, 'logprob': -0.07,
                           'speaker_id': 'speaker_0', 'characters': [{'text': 'T', 'start': 0, 'end': 0.2}]}],
            })

        rec = self.recording
        client = ElevenLabs(api_key='placeholder', httpx_client=httpx.Client(transport=httpx.MockTransport(speech)))
        with patch.object(type(self.settings), 'get_elevenlabs_client', return_value=client):
            rec.get_transcript()
            rec.get_transcript()
            self.assertTrue(rec.transcription_pending)
            self.assertEqual(calls, [])
            rec.transcribe_recording(False, 'summary')
            rec.get_transcript()
        self.assertEqual(len(calls), 1, rec.transcription_error)
        self.assertEqual(calls[0].url.path, '/v1/speech-to-text')
        for field in [b'audio-sample', b'scribe_v3', b'keyterms', b'secondary_language_codes', b'num_speakers']:
            self.assertIn(field, calls[0].content)
        self.assertEqual(rec.elevenlabs_stt_state, 'done')
        self.assertEqual(rec.elevenlabs_stt_id, 'tr_42')
        self.assertEqual(rec.elevenlabs_stt_words[0]['speaker_id'], 'speaker_0')
        self.assertEqual(rec.elevenlabs_stt_words[0]['characters'][0]['text'], 'T')
        self.assertFalse(rec.transcription_pending)

    def test_summary_failure_preserves_result(self):
        rec = self.recording
        text = 'One two three four five six seven eight nine'
        with patch.object(type(self.settings), 'get_elevenlabs_client') as sdk, \
                patch.object(type(self.settings), 'get_openai_client'), \
                patch.object(type(rec), 'make_summary', side_effect=[RuntimeError('sensitive'), {'summary': 'OK'}]):
            convert = sdk.return_value.speech_to_text.convert
            convert.return_value = SimpleNamespace(text=text)
            rec.transcribe_recording('test', 'summary')
            self.assertEqual(rec.transcript, text)
            self.assertNotIn('sensitive', rec.transcription_error)
            rec.transcribe_recording('test', 'summary')
            self.assertFalse(rec.transcription_error)
            self.assertIn('OK', rec.summary)
            convert.assert_called_once()

    def test_worker_commits_the_transcript_before_the_summary(self):
        rec = self.recording
        worker = rec.with_context(_elevenlabs_worker=_CRON, cron_id=1)
        with patch.object(type(self.settings), 'get_elevenlabs_client') as sdk, \
                patch.object(self.env.cr, 'commit') as commit, patch.object(self.env.cr, 'rollback'), \
                patch.object(type(rec), '_scribe_summary', autospec=True,
                             side_effect=[TransactionRollbackError(), None]) as summary:
            states = []
            commit.side_effect = lambda: states.append((rec.elevenlabs_stt_state, rec.transcript))
            sdk.return_value.speech_to_text.convert.return_value = SimpleNamespace(text='Paid transcript')
            worker.transcribe_recording('test', 'summary')
            sdk.return_value.speech_to_text.convert.assert_called_once()
        # A conflict repeats the summary only.
        self.assertEqual(summary.call_count, 2)
        self.assertEqual(states, [('sending', False), ('done', 'Paid transcript')])

    def test_uncertain_transcription_stops_until_reconciled(self):
        rec = self.recording
        with patch.object(type(self.settings), 'get_elevenlabs_client') as sdk:
            convert = sdk.return_value.speech_to_text.convert
            convert.side_effect = TimeoutError('secret')
            rec.transcribe_recording(False, '')
            self.assertEqual(rec.elevenlabs_stt_state, 'unknown')
            self.assertNotIn('secret', rec.transcription_error)
            self.assertEqual(convert.call_args.kwargs['request_options']['max_retries'], 0)
            rec.transcribe_recording(False, '')
            with self.assertRaises(ValidationError):
                rec.get_transcript()
            rec.elevenlabs_stt_id = 'tr_verified'
            sdk.return_value.speech_to_text.transcripts.get.return_value = SimpleNamespace(text='Recovered')
            rec.action_recover_scribe()
            self.assertEqual(rec.transcript, 'Recovered')
            convert.assert_called_once()

    def test_clear_unconfirmed_submission_with_another_transcript(self):
        rec = self.recording
        rec.write({'elevenlabs_stt_state': 'unknown', 'transcript': 'Supplied by the provider'})
        rec.action_clear_scribe()
        self.assertFalse(rec.elevenlabs_stt_state)
        self.assertEqual(rec.transcript, 'Supplied by the provider')

    def test_recording_without_media_is_not_queued(self):
        rec = self.recording.create({'sid': 'no_media'})
        with self.assertRaises(ValidationError):
            rec.get_transcript()
        self.assertFalse(rec.get_transcript(fail_silently=True))
        self.assertFalse(rec.elevenlabs_stt_state)

    def test_database_conflict_reaches_the_worker(self):
        rec = self.recording
        with patch.object(type(self.settings), 'get_elevenlabs_client'), \
                patch.object(type(rec), '_fetch_media_to', side_effect=TransactionRollbackError()):
            with self.assertRaises(TransactionRollbackError):
                rec.transcribe_recording(False, '')

    def test_queued_state_clears_when_transcript_arrives(self):
        rec = self.recording
        rec.get_transcript()
        self.assertEqual(rec.elevenlabs_stt_state, 'queued')
        rec.transcript = 'Supplied by the provider'
        # Keep the shared worker from committing the test transaction.
        rec.transcription_pending = False
        self.env['connect.recording'].search([('transcription_pending', '=', True)]).transcription_pending = False
        rec._cron_transcribe_recordings()
        self.assertFalse(rec.elevenlabs_stt_state)

    def test_plain_summary_is_escaped_in_list(self):
        self.recording.elevenlabs_summary = 'Wrote to Ann <ann@example.com>\nCall back'
        self.assertIn('&lt;ann@example.com&gt;', self.recording.list_summary)
        self.assertIn('<br', self.recording.list_summary)

    def test_retry_requires_enabled_provider(self):
        prompt = self.prompts.create({'text': 'Welcome'})
        prompt.state = 'failed'
        self.settings.elevenlabs_enabled = False
        with self.assertRaises(ValidationError):
            prompt.action_retry()
        self.assertEqual(prompt.state, 'failed')

    def test_missing_media_never_sent(self):
        rec = self.recording
        with patch.object(type(self.settings), 'get_elevenlabs_client') as sdk, \
                patch.object(type(rec), '_fetch_media_to', side_effect=ValueError('secret')):
            rec.transcribe_recording(False, '')
            self.assertEqual(rec.elevenlabs_stt_state, 'failed')
            self.assertNotIn('secret', rec.transcription_error)
            sdk.return_value.speech_to_text.convert.assert_not_called()

    def test_speech_option_limits(self):
        for vals in ({'elevenlabs_speakers': 33}, {'elevenlabs_keyterms': 'unwanted<text>'},
                     {'elevenlabs_stt_model': 'scribe_v1'}, {'elevenlabs_language': 'incorrect'}):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.settings.write(vals)
        self.settings.elevenlabs_tts_language = 'fr'
        with self.assertRaises(ValidationError):
            self.settings._prompt_options()

    def test_streamed_prompt_with_dictionary_and_model(self):
        models = self.env['connect.elevenlabs_model']
        model = models.create({'kind': 'tts', 'name': 'Flash', 'remote_id': 'eleven_flash_v2_5', 'languages': 'en, ro'})
        dictionary = models.create({'kind': 'dictionary', 'remote_id': 'dict-test', 'name': 'Names', 'version_id': 'v2'})
        self.settings.write({'elevenlabs_tts_model': model.id, 'elevenlabs_tts_language': 'ro',
                             'elevenlabs_tts_dictionaries': [Command.set(dictionary.ids)]})
        calls = []

        def speech(request):
            calls.append(request)
            return httpx.Response(200, content=b'ID3Test')

        client = ElevenLabs(api_key='placeholder', httpx_client=httpx.Client(transport=httpx.MockTransport(speech)))
        with patch.object(type(self.settings), 'get_elevenlabs_client', return_value=client):
            prompt = self.prompts.create({'text': 'Public welcome'})
            self.assertEqual(prompt.state, 'queued')
            self.assertFalse(calls)
            self.prompts._cron_prompts()
            prompt._regenerate_file()
            self.prompts._cron_prompts()
            self.assertEqual(prompt.state, 'done', prompt.problem)
            self.assertEqual(prompt.file.content, b'ID3Test')
            self.assertIn(prompt.filename, prompt.get_file_path())
            self.assertEqual(len(calls), 1)
            self.assertIn('/text-to-speech/mock_tts/stream', calls[0].url.path)
            self.assertIn(b'dict-test', calls[0].content)
            self.assertIn(b'eleven_flash_v2_5', calls[0].content)

    def test_prompt_timeout_requires_manual_review(self):
        with patch.object(type(self.settings), 'get_elevenlabs_client') as sdk:
            stream = sdk.return_value.text_to_speech.stream
            stream.side_effect = TimeoutError('private')
            prompt = self.prompts.create({'text': 'Welcome'})
            self.prompts._cron_prompts()
            self.prompts._cron_prompts()
            self.assertFalse(prompt.file)
            self.assertEqual(prompt.state, 'unknown')
            self.assertNotIn('private', prompt.problem)
            stream.assert_called_once()
