from odoo.addons.connect import compat
from types import SimpleNamespace
from unittest.mock import patch, MagicMock

from psycopg2.errors import DeadlockDetected, SerializationFailure

from odoo.tests import new_test_user, tagged
from odoo.exceptions import ValidationError
from odoo.tools import mute_logger

from .common import ConnectTestCommon


@tagged('at_install', '-post_install')
class TestRecording(ConnectTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.call = cls._create_call(
            caller='+15551111111',
            called='+15552222222',
            status='completed',
            duration=60,
        )
        cls.recording = cls.env['connect.recording'].with_context(
            skip_transcription=True,
        ).create({
            'call': cls.call.id,
            'media_url': 'https://example.com/recording.mp3',
            'duration': 60,
            'status': 'completed',
            'caller_number': '+15551111111',
            'called_number': '+15552222222',
        })

    def test_create_recording(self):
        """Test basic recording creation."""
        self.assertTrue(self.recording.id)
        self.assertEqual(self.recording.duration, 60)

    def test_users_include_all_recording_participants(self):
        """Users combines recording and linked-call Odoo users."""
        self.call.write({
            'caller_user': self.admin_user.id,
            'called_users': [(6, 0, [self.basic_user.id])],
            'answered_user': self.basic_user.id,
        })
        self.recording.called_user = self.portal_user

        self.assertEqual(
            set(self.recording.users.ids),
            {self.admin_user.id, self.basic_user.id, self.portal_user.id},
        )

    def test_duration_human(self):
        """Test duration_human computes HH:MM."""
        self.assertEqual(self.recording.duration_human, '01:00')

    def test_duration_human_zero(self):
        """Test duration_human for zero."""
        rec = self.env['connect.recording'].with_context(
            skip_transcription=True).create({
            'duration': 0,
        })
        self.assertEqual(rec.duration_human, '00:00')

    def test_recording_widget_with_media_url(self):
        """Test recording widget generates audio tag with proxy URL."""
        self.env['connect.settings'].set_param('proxy_recordings', True)
        widget = self.recording.recording_widget
        self.assertIn('<audio', widget)
        self.assertIn('/connect/recording/', widget)

    def test_recording_widget_without_media(self):
        """Test recording widget is empty without media."""
        rec = self.env['connect.recording'].with_context(
            skip_transcription=True).create({})
        self.assertEqual(rec.recording_widget, '')

    def test_list_view_summary(self):
        """Test list_view_summary mirrors summary."""
        self.recording.summary = '<p>Test Summary</p>'
        compat.invalidate_recordset(self.recording)
        self.assertEqual(self.recording.list_view_summary, self.recording.summary)

    def test_sync_summary_to_call(self):
        """Test summary constraint syncs summary to linked call."""
        self.recording.summary = '<p>Synced Summary</p>'
        self.assertEqual(self.call.summary, self.recording.summary)

    def test_sync_transcript_to_call(self):
        """The call keeps a durable copy of the recording transcript."""
        self.recording.transcript = 'Durable transcript'
        self.assertEqual(self.call.transcript, 'Durable transcript')

    def test_unlink_recording_preserves_call_analysis(self):
        """Deleting audio metadata does not delete call analysis."""
        call = self._create_call(status='completed')
        recording = self.env['connect.recording'].with_context(
            skip_transcription=True,
        ).create({
            'call': call.id,
            'transcript': 'Keep this transcript',
            'summary': '<p>Keep this summary</p>',
        })

        recording.unlink()

        self.assertEqual(call.transcript, 'Keep this transcript')
        self.assertEqual(call.summary, '<p>Keep this summary</p>')

    def test_get_transcript_no_key(self):
        """Test get_transcript raises ValidationError without API key."""
        self.env['connect.settings'].sudo().set_param('openai_api_key', False)
        with self.assertRaises(ValidationError):
            self.recording.get_transcript()

    def test_get_transcript_no_key_silent(self):
        """Test get_transcript returns False silently without API key."""
        self.env['connect.settings'].sudo().set_param('openai_api_key', False)
        result = self.recording.get_transcript(fail_silently=True)
        self.assertFalse(result)

    def test_get_transcript_no_media_url(self):
        """Test get_transcript raises when no media_url."""
        rec = self.env['connect.recording'].with_context(
            skip_transcription=True).create({})
        self.env['connect.settings'].set_param('openai_api_key', 'test-key')
        with self.assertRaises(ValidationError):
            rec.get_transcript()

    def test_transcribe_recording_from_attachment(self):
        """Test transcribe_recording reads the attachment when no media_url."""
        rec = self.env['connect.recording'].with_context(
            skip_transcription=True).create({
            'recording_attachment': b'YXVkaW9fZGF0YQ==',
            'recording_filename': 'recording.ogg',
            'duration': 5,
        })
        with self.mock_openai_client(summary_text='<p>Attachment Summary</p>'):
            with patch('odoo.addons.connect.models.recording.requests.get') as mock_get:
                rec.transcribe_recording('test-key', 'Summarize this')
                mock_get.assert_not_called()
        self.assertEqual(rec.summary, '<p>Attachment Summary</p>')
        self.assertFalse(rec.transcription_error)

    def test_get_transcript_attachment_only(self):
        """Test get_transcript accepts attachment-only recordings."""
        rec = self.env['connect.recording'].with_context(
            skip_transcription=True).create({
            'recording_attachment': b'YXVkaW9fZGF0YQ==',
            'recording_filename': 'recording.wav',
        })
        self.env['connect.settings'].set_param('openai_api_key', 'test-key')
        with self.mock_openai_client():
            # Must not raise 'Recording is not available yet!'
            rec.get_transcript()
        self.assertFalse(rec.transcription_error)

    def test_transcribe_recording_mock(self):
        """Test transcribe_recording with mocked OpenAI."""
        self.recording.transcription_pending = True
        with self.mock_openai_client(
            summary_text='<p>AI Summary</p>',
            transcript_duration=30,
        ):
            with patch('odoo.addons.connect.models.recording.requests.get') as mock_get:
                mock_response = MagicMock()
                mock_response.raise_for_status = MagicMock()
                mock_response.iter_content = MagicMock(return_value=[b'audio_data'])
                mock_get.return_value = mock_response

                self.recording.transcribe_recording('test-key', 'Summarize this')
                self.assertEqual(self.recording.summary, '<p>AI Summary</p>')
                self.assertEqual(self.recording.transcription_price, '0.003')
                self.assertFalse(self.recording.transcription_pending)

    def test_transcription_price_uses_openai_usage_seconds(self):
        """Billable usage takes precedence over raw audio duration."""
        transcript = SimpleNamespace(
            duration=90,
            usage=SimpleNamespace(seconds=30),
        )

        self.assertEqual(
            self.recording._get_transcription_price(transcript),
            '0.003',
        )

    def test_successful_transcription_can_delete_recording(self):
        """Opt-in retention deletes audio after persisting call analysis."""
        call = self._create_call(status='completed')
        recording = self.env['connect.recording'].with_context(
            skip_transcription=True,
        ).create({
            'call': call.id,
            'media_url': 'https://example.com/delete-me.mp3',
        })
        self.env['connect.settings'].set_param(
            'delete_recording_after_transcription', True)

        with self.mock_openai_client(
            summary_text='<p>Persistent summary</p>',
        ) as mock_client:
            mock_client.audio.transcriptions.create.return_value.segments = [
                MagicMock(start=0, text='Persistent transcript of a call about the order delivery'),
            ]
            with patch(
                'odoo.addons.connect.models.recording.requests.get',
            ) as mock_get:
                mock_response = MagicMock()
                mock_response.raise_for_status = MagicMock()
                mock_response.iter_content = MagicMock(
                    return_value=[b'audio_data'])
                mock_get.return_value = mock_response
                recording.transcribe_recording('test-key', 'Summarize this')

        self.assertFalse(recording.exists())
        self.assertIn('Persistent transcript', call.transcript)
        self.assertEqual(call.summary, '<p>Persistent summary</p>')

    def test_failed_summary_keeps_recording(self):
        """Processing errors keep the audio available for a retry."""
        call = self._create_call(status='completed')
        recording = self.env['connect.recording'].with_context(
            skip_transcription=True,
        ).create({
            'call': call.id,
            'media_url': 'https://example.com/retry-me.mp3',
        })
        self.env['connect.settings'].set_param(
            'delete_recording_after_transcription', True)

        with self.mock_openai_client() as mock_client:
            mock_client.audio.transcriptions.create.return_value.segments = [
                MagicMock(start=0, text='Transcript before summary error about the order delivery'),
            ]
            with patch(
                'odoo.addons.connect.models.recording.requests.get',
            ) as mock_get, patch(
                'odoo.addons.connect.models.recording.Recording.make_summary',
                return_value={'transcription_error': 'Summary failed'},
            ):
                mock_response = MagicMock()
                mock_response.raise_for_status = MagicMock()
                mock_response.iter_content = MagicMock(return_value=[b'audio'])
                mock_get.return_value = mock_response
                recording.transcribe_recording('test-key', 'Summarize this')

        self.assertTrue(recording.exists())
        self.assertEqual(recording.transcription_error, 'Summary failed')
        self.assertIn('Transcript before summary error', call.transcript)

    def test_recording_without_call_is_not_auto_deleted(self):
        """Orphan analysis stays on its recording because no call can own it."""
        recording = self.env['connect.recording'].with_context(
            skip_transcription=True,
        ).create({
            'media_url': 'https://example.com/orphan.mp3',
        })
        self.env['connect.settings'].set_param(
            'delete_recording_after_transcription', True)

        with self.mock_openai_client() as mock_client:
            mock_client.audio.transcriptions.create.return_value.segments = [
                MagicMock(start=0, text='Orphan transcript of a call about the order delivery'),
            ]
            with patch(
                'odoo.addons.connect.models.recording.requests.get',
            ) as mock_get:
                mock_response = MagicMock()
                mock_response.raise_for_status = MagicMock()
                mock_response.iter_content = MagicMock(return_value=[b'audio'])
                mock_get.return_value = mock_response
                recording.transcribe_recording('test-key', 'Summarize this')

        self.assertTrue(recording.exists())
        self.assertIn('Orphan transcript', recording.transcript)

    def test_make_summary_uses_default_gpt5_model(self):
        """Test summaries use the configured GPT-5-compatible parameters."""
        self.env['connect.settings'].set_param(
            'openai_summary_model', 'gpt-5.4-mini')
        with patch.dict(
            'odoo.addons.connect.models.recording.os.environ',
            {'OPENAI_COMPLETION_MODEL': ''},
        ):
            with self.mock_openai_client() as mock_client:
                self.recording.make_summary(
                    mock_client, 'Summarize this', 'Test transcript')

        params = mock_client.chat.completions.create.call_args.kwargs
        self.assertEqual(params['model'], 'gpt-5.4-mini')
        self.assertEqual(params['max_completion_tokens'], 4096)
        self.assertNotIn('max_tokens', params)
        self.assertNotIn('temperature', params)

    def test_plain_text_summary_keeps_its_lines(self):
        for answer, expected in (
                ('Agreed:\n- price < 5\n- delivery', 'Agreed:<br/>- price &lt; 5<br/>- delivery'),
                ('<p>Agreed</p>', '<p>Agreed</p>')):
            with self.subTest(answer=answer), self.mock_openai_client(summary_text=answer) as client:
                result = self.recording.make_summary(client, 'Summarize this', 'Test transcript')
                self.assertIn(expected, str(result['summary']))

    def test_make_summary_uses_selected_legacy_model(self):
        """Test administrators can retain the previous GPT-4o behavior."""
        self.env['connect.settings'].set_param('openai_summary_model', 'gpt-4o')
        with patch.dict(
            'odoo.addons.connect.models.recording.os.environ',
            {'OPENAI_COMPLETION_MODEL': ''},
        ):
            with self.mock_openai_client() as mock_client:
                self.recording.make_summary(
                    mock_client, 'Summarize this', 'Test transcript')

        params = mock_client.chat.completions.create.call_args.kwargs
        self.assertEqual(params['model'], 'gpt-4o')
        self.assertEqual(params['max_tokens'], 4096)
        self.assertNotIn('max_completion_tokens', params)
        self.assertEqual(params['temperature'], 0.5)

    def test_update_transcript(self):
        """Test update_transcript writes transcript and summary."""
        self.recording.transcription_pending = True
        with self.mock_connect_reload_view():
            self.recording.update_transcript({
                'transcript': 'Hello world, this is a test call about the order.',
                'summary': '<p>Summary</p>',
                'transcription_price': 0.003,
            })
        self.assertEqual(
            self.recording.transcript,
            'Hello world, this is a test call about the order.')
        self.assertEqual(self.recording.summary, '<p>Summary</p>')
        self.assertEqual(self.recording.transcription_price, '0.003')
        self.assertFalse(self.recording.transcription_pending)

    def test_update_transcript_syncs_to_call(self):
        """Test update_transcript updates linked call analysis."""
        with self.mock_connect_reload_view():
            self.recording.update_transcript({
                'transcript': 'Test call about the order delivery tomorrow morning please.',
                'summary': '<p>Call Summary</p>',
            })
        self.assertEqual(self.call.summary, '<p>Call Summary</p>')
        self.assertEqual(
            self.call.transcript,
            'Test call about the order delivery tomorrow morning please.')
        self.assertFalse(self.recording.transcription_price)

    def test_create_with_transcription_enabled(self):
        """Test create triggers transcription when enabled."""
        self.env['connect.settings'].set_param('transcript_calls', True)
        self.env['connect.settings'].set_param('openai_api_key', 'test-key')
        with self.mock_openai_client():
            with patch('odoo.addons.connect.models.recording.requests.get') as mock_get:
                mock_response = MagicMock()
                mock_response.raise_for_status = MagicMock()
                mock_response.iter_content = MagicMock(return_value=[b'data'])
                mock_get.return_value = mock_response

                rec = self.env['connect.recording'].create({
                    'media_url': 'https://example.com/test.mp3',
                    'duration': 10,
                })
                self.assertTrue(rec.id)
                self.assertTrue(rec.transcription_pending)

    def test_cron_continues_after_an_aborted_transaction(self):
        """A database error on one recording must not block the queue."""
        Recording = self.env['connect.recording']
        Recording.search([('transcription_pending', '=', True)]).transcription_pending = False
        recs = Recording.with_context(skip_transcription=True).create([
            {'media_url': 'https://example.com/one.mp3', 'transcription_pending': True},
            {'media_url': 'https://example.com/two.mp3', 'transcription_pending': True},
        ])
        self.env.cr.flush()
        self.env.cr.execute('SAVEPOINT connect_cron')
        seen = []

        def roll_back():
            self.env.cr.clear()
            self.env.cr.execute('ROLLBACK TO SAVEPOINT connect_cron')

        def transcribe(rec, fail_silently=False):
            seen.append(rec.id)
            if rec == recs[0]:
                rec.env.cr.execute('SELECT 1 / 0')

        with patch(
            'odoo.addons.connect.models.recording.Recording.get_transcript',
            autospec=True, side_effect=transcribe,
        ), patch.object(self.env.cr, 'commit'), patch.object(
            self.env.cr, 'rollback', side_effect=roll_back,
        ) as rollback, mute_logger(
            'odoo.addons.connect.models.recording', 'odoo.sql_db',
        ):
            Recording._cron_transcribe_recordings()

        rollback.assert_called_once_with()
        self.assertEqual(seen, recs.ids)
        self.assertFalse(any(recs.mapped('transcription_pending')))

    def test_cron_retries_after_a_transaction_conflict(self):
        """A conflict or deadlock keeps the recording in the queue."""
        Recording = self.env['connect.recording']
        Recording.search([('transcription_pending', '=', True)]).transcription_pending = False
        rec = Recording.with_context(skip_transcription=True).create({
            'media_url': 'https://example.com/conflict.mp3', 'transcription_pending': True})
        for error in (SerializationFailure, DeadlockDetected):
            with patch(
                'odoo.addons.connect.models.recording.Recording.get_transcript',
                side_effect=error(),
            ), patch.object(self.env.cr, 'commit') as commit, patch.object(
                self.env.cr, 'rollback',
            ) as rollback:
                Recording._cron_transcribe_recordings()
            rollback.assert_called_once_with()
            commit.assert_not_called()
            self.assertTrue(rec.transcription_pending)

    def test_silent_audio_is_not_a_transcription_error(self):
        rec = self.env['connect.recording'].with_context(skip_transcription=True).create({
            'recording_attachment': b'YXVkaW9fZGF0YQ==', 'recording_filename': 'silence.wav'})
        with self.mock_openai_client() as client:
            client.audio.transcriptions.create.return_value.segments = None
            rec.transcribe_recording('test-key', 'Summarize this')
        self.assertFalse(rec.transcription_error)
        self.assertFalse(rec.transcript)

    def test_cron_keeps_results_written_before_an_error(self):
        """A failed audio cleanup must not discard a paid transcript."""
        Recording = self.env['connect.recording']
        Recording.search([('transcription_pending', '=', True)]).transcription_pending = False
        rec = Recording.with_context(skip_transcription=True).create({
            'media_url': 'https://example.com/kept.mp3', 'transcription_pending': True})

        def transcribe(rec, fail_silently=False):
            rec.transcript = 'Paid transcript'
            raise ValidationError('Cleanup failed')

        with patch(
            'odoo.addons.connect.models.recording.Recording.get_transcript',
            autospec=True, side_effect=transcribe,
        ), patch.object(self.env.cr, 'commit') as commit, patch.object(
            self.env.cr, 'rollback',
        ) as rollback, mute_logger('odoo.addons.connect.models.recording'):
            Recording._cron_transcribe_recordings()

        rollback.assert_not_called()
        commit.assert_called_once_with()
        self.assertEqual(rec.transcript, 'Paid transcript')
        self.assertFalse(rec.transcription_pending)

    def test_languages_without_spaces_are_summarizable(self):
        check = self.env['connect.recording']._is_summarizable
        self.assertTrue(check('00:00:00 ' + '\u6211\u60f3\u8be2\u95ee\u8ba2\u5355' * 3))
        self.assertFalse(check('00:00:00 \u4f60\u597d'))

    def test_users_when_the_call_is_not_readable(self):
        """An inaccessible call must not break the recording list."""
        user = new_test_user(
            self.env, login='recording_only', groups='base.group_user,connect.group_user')
        self.recording.called_user = user
        recording = self.recording.with_user(user)
        compat.invalidate_recordset(recording)
        self.assertFalse(compat.has_access(self.call.with_user(user), 'read'))
        self.assertEqual(recording.users, user)

    def test_cron_skips_already_transcribed_pending_recording(self):
        """The cron clears stale work without retranscribing it."""
        self.env['connect.recording'].search([
            ('transcription_pending', '=', True),
        ]).transcription_pending = False
        rec = self.env['connect.recording'].with_context(
            skip_transcription=True,
        ).create({
            'media_url': 'https://example.com/already-done.mp3',
            'transcript': 'Already transcribed',
            'transcription_pending': True,
        })

        with patch(
            'odoo.addons.connect.models.recording.Recording.get_transcript',
        ) as mock_get_transcript, patch.object(
            self.env.cr, 'commit',
        ) as mock_commit:
            self.env['connect.recording']._cron_transcribe_recordings()

        mock_get_transcript.assert_not_called()
        mock_commit.assert_called_once_with()
        self.assertFalse(rec.transcription_pending)
