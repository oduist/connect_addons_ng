from unittest.mock import patch

from odoo.addons.connect import compat
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from ..models.recording_access import Recording as TwilioRecording
from .audio_common import AudioCommon
from .common import response


@tagged('at_install', '-post_install')
class TestAudioLifecycle(AudioCommon):
    def test_only_connected_operator_can_pause_and_resume(self):
        active = dict(self.audio, status='in-progress')
        paused = dict(active, status='paused')
        with self.assertRaises(AccessError):
            self.call.with_user(self.other).action_twilio_pause_audio()
        self.http.assert_not_called()
        call = self.call.with_user(self.owner)
        self.http.side_effect = [
            response({'recordings': [active]}), response(active), response(paused),
            response({'recordings': [paused]}), response(paused),
            response({'recordings': [paused]}), response(paused), response(active),
        ]
        call.action_twilio_pause_audio()
        self.assertTrue(call.twilio_audio_paused)
        call.action_twilio_pause_audio()
        call.action_twilio_resume_audio()
        self.assertFalse(call.twilio_audio_paused)
        posts = [c for c in self.http.call_args_list if c.args[0] == 'POST']
        self.assertEqual(len(posts), 2)
        self.assertEqual(posts[0].kwargs['data'], {'Status': 'paused', 'PauseBehavior': 'silence'})
        self.assertTrue(posts[1].args[1].endswith('/Calls/%s/Recordings/%s.json' % (self.leg_sid, self.sid)))
        self.assertEqual(posts[1].kwargs['data'], {'Status': 'in-progress'})

    def test_multiple_or_foreign_active_recordings_do_not_change(self):
        active = dict(self.audio, status='in-progress')
        for rows in ([active, dict(active, sid='RE' + '1' * 32)], [dict(active, account_sid='AC' + '2' * 32)]):
            self.http.side_effect = [response({'recordings': rows})]
            with self.assertRaises(UserError):
                self.call.action_twilio_pause_audio()
        self.assertTrue(all(c.args[0] == 'GET' for c in self.http.call_args_list))

    def test_single_track_always_uses_mono(self):
        self.settings.write({'twilio_recording_track': 'inbound', 'twilio_recording_mono': False,
                             'twilio_recording_trim': 'do-not-trim'})
        self.assertEqual(self.settings._twilio_capture_options()['recording_channels'], 'mono')
        self.http.side_effect = [response(dict(self.audio, status='in-progress'), 201)]
        self.env['connect.channel'].with_user(self.owner).start_softphone_recording({
            'provider': 'twilio', 'channel_sid': self.leg_sid})
        data = self.http.call_args.kwargs['data']
        self.assertEqual((data['RecordingTrack'], data['RecordingChannels']), ('inbound', 'mono'))

    def test_recover_tracks_and_guarded_removal(self):
        with self.assertRaises(AccessError):
            self.call.with_user(self.owner).action_twilio_recover_audio()
        self.http.side_effect = [response({'recordings': [self.audio]}), response(dict(self.audio, track='both'))]
        self.call.action_twilio_recover_audio()
        self.assertEqual(self.http.call_args_list[0].kwargs['params']['CallSid'], self.leg_sid)
        rec = self.call.recording_ids
        self.assertEqual((rec.twilio_audio_track, rec.twilio_audio_channels, rec.price_unit), ('both', 2, 'USD'))
        self.assertFalse(rec.twilio_can_remove_audio or rec.twilio_can_remove_result)
        self.assertIn('USD', rec.twilio_audio_cost)
        self.assertTrue(rec.with_user(self.owner).recording_widget)
        with self.assertRaises(AccessError):
            rec.with_user(self.other).read(['media_url'])
        with self.assertRaises(AccessError):
            rec.action_twilio_remove_audio()
        self.settings.twilio_delete_recordings = True
        self.http.side_effect = [response(dict(self.audio, call_sid='CA' + 'c' * 32))]
        with self.assertRaises(UserError):
            rec.action_twilio_remove_audio()
        self.http.side_effect = [response(self.audio), response(status=204)]
        rec.action_twilio_remove_audio()
        self.assertEqual(self.http.call_args.args[0], 'DELETE')
        self.assertTrue(self.http.call_args.args[1].endswith('/Calls/%s/Recordings/%s.json' % (self.leg_sid, self.sid)))
        self.assertTrue(self.webhook.on_recording_status(self.form))
        self.assertFalse(rec.media_url or rec.recording_widget)
        self.assertTrue(rec.twilio_audio_deleted)
        with self.assertRaises(UserError):
            rec.sync()

    def test_finished_recording_clears_its_pause(self):
        self.call.twilio_paused_sid = 'RE' + '1' * 32
        self._record()
        self.assertTrue(self.call.twilio_audio_paused)
        self.sid = 'RE' + '1' * 32
        self.form = dict(self.form, RecordingSid=self.sid)
        self.audio = dict(self.audio, sid=self.sid)
        self._record()
        self.assertFalse(self.call.twilio_audio_paused)

    def test_empty_voicemail_gives_way_to_a_message(self):
        empty = 'RE' + '1' * 32
        self.assertTrue(self.webhook._twilio_completion(
            dict(self.form, RecordingSid=empty, RecordingStatus='absent'), voicemail=True))
        self.assertEqual(self.call.twilio_voicemail_sid, empty)
        self._record(True, source='RecordVerb')
        self.assertEqual(self.call.twilio_voicemail_sid, self.sid)
        self.assertEqual(self.call.voicemail_url, self.url)
        self.webhook._twilio_completion(
            dict(self.form, RecordingSid='RE' + '2' * 32, RecordingStatus='absent'), voicemail=True)
        self.assertEqual(self.call.voicemail_url, self.url)

    def test_missing_audio_does_not_hide_an_earlier_recording(self):
        rec = self._record()
        self.webhook.on_recording_status(
            dict(self.form, RecordingSid='RE' + '1' * 32, RecordingStatus='absent'))
        self.assertEqual(len(self.call.recording_ids), 2)
        compat.invalidate_recordset(self.call, ['recording', 'recording_widget'])
        self.assertEqual(self.call.recording, rec)
        self.assertTrue(self.call.recording_widget)

    def test_voicemail_recipient_does_not_get_a_colleagues_recording(self):
        self.call.write({'called_users': [(4, self.other.id)], 'voicemail_url': self.url,
                         'twilio_voicemail_sid': self.sid})
        self.records.create({'call': self.call.id, 'sid': 'RE' + '1' * 32, 'media_url': self.url})
        clip = self.records.create({'call': self.call.id, 'sid': self.sid, 'media_url': self.url,
                                    'called_user': self.other.id, 'twilio_voicemail': True})
        self.env['base'].flush()
        self.env.cache.invalidate()
        call = self.call.with_user(self.other)
        # The voicemail player checks the clip with sudo before the card is read.
        self.assertTrue(call.voicemail_widget)
        self.assertFalse(call.recording_widget)
        self.assertFalse(call.recording)
        self.assertEqual(call.recording_ids, clip)

    def test_s3_copy_survives_removal_and_cannot_rebind(self):
        self.settings.write({'aws_s3_bucket_prefix': 'audio-', 'aws_s3_bucket': 'example'})
        self.settings.write({'s3_recordings_enabled': True, 'twilio_delete_recordings': True})
        location = 'https://audio-example.s3.us-east-1.amazonaws.com/private/audio.mp3'
        rec = self._record(media_url=location)
        self.http.side_effect = [response(self.audio), response(status=204)]
        rec.action_twilio_remove_audio()
        self.assertTrue(rec.twilio_audio_deleted)
        self.assertEqual(rec.media_url, location)
        self.assertEqual(rec.status, 'completed')
        self.assertTrue(self.webhook.on_recording_status(self.form))
        self.assertEqual(rec.media_url, location)

    def test_missing_does_not_replace_good_audio(self):
        self.assertTrue(self.webhook.on_recording_status(dict(self.form, RecordingStatus='absent', ErrorCode='16101')))
        missing = self.call.recording_ids
        self.assertEqual(missing.twilio_audio_error, '16101')
        self.assertFalse(missing.recording_widget or missing.transcription_pending)
        self.http.assert_not_called()
        self.assertEqual(self._record(), missing)
        self.webhook.on_recording_status(dict(self.form, RecordingStatus='failed', ErrorCode='16115'))
        self.assertEqual(missing.media_url, self.url)
        self.assertEqual(missing.twilio_audio_track, 'both')

    def test_other_provider_can_skip_before_transcription_policy(self):
        rec = self.env['connect.recording'].create({'call': self.call.id})
        # Intercept the next adapter, which need not be the core implementation.
        mro = type(rec).__mro__
        adapter = next(cls for cls in mro[mro.index(TwilioRecording) + 1:] if 'get_transcript' in vars(cls))
        with patch.object(adapter, 'get_transcript', return_value=False) as downstream, \
                patch.object(type(rec), '_check_transcription_access') as policy:
            self.assertFalse(TwilioRecording.get_transcript(rec, fail_silently=True))
            downstream.assert_called_once_with(fail_silently=True)
            policy.assert_not_called()

    def test_encrypted_voicemail_no_playback_or_openai(self):
        self.settings.set_param('transcript_calls', True)
        key = 'CR' + '1' * 32
        rec = self._record(True, source='RecordVerb', encryption_details={'public_key_sid': key,
                                                                         'encrypted_cek': 'private'})
        self.assertEqual(rec.twilio_audio_key, key)
        self.assertEqual(rec.twilio_audio_state, 'encrypted')
        self.assertFalse(self.call.voicemail_url or rec.media_url or rec.transcription_pending)
        self.assertFalse(rec._get_media_src(False) or rec._get_media_download_url())
        with self.assertRaises(UserError):
            rec._fetch_media_to(None)
        with self.assertRaises(UserError):
            rec.get_transcript()
        self.assertFalse(rec.get_transcript(fail_silently=True))
        with self.assertRaises(AccessError):
            rec.with_user(self.other).get_transcript(fail_silently=True)
        self.assertFalse(rec.with_user(self.owner).recording_widget)
        with self.assertRaises(AccessError):
            rec.with_user(self.owner).read(['twilio_audio_key'])

    def test_review_is_sticky_and_bound_to_confirmed_result(self):
        self.settings.write({'twilio_require_redaction': True, 'transcript_calls': True})
        rec = self._record()
        self.assertFalse(rec.media_url or rec.transcription_pending)
        self.assertEqual(rec.twilio_audio_state, 'review')
        self.settings.twilio_require_redaction = False
        self.http.side_effect = [response(self.audio), response(self.audio), response(dict(self.audio, duration='31'))]
        rec.sync()
        self.assertFalse(rec.media_url)
        rec.twilio_review_reference = 'Case 125'
        with self.assertRaises(AccessError):
            rec.with_user(self.owner).action_twilio_release_audio()
        rec.action_twilio_release_audio()
        self.assertEqual(rec.twilio_audio_state, 'redacted')
        self.assertEqual(rec._get_media_src(False), '/connect/recording/%s' % rec.id)
        rec.sync()
        self.assertEqual(rec.twilio_audio_state, 'review')
        self.assertFalse(rec.twilio_reviewed_at or rec.media_url)

    def test_long_recording_and_unverified_s3_never_released(self):
        self.settings.twilio_require_redaction = True
        rec = self._record(duration='601')
        rec.twilio_review_reference = 'Review 2'
        self.http.side_effect = [response(dict(self.audio, duration='601'))]
        with self.assertRaises(UserError):
            rec.action_twilio_release_audio()
        self.settings.write({'aws_s3_bucket_prefix': 'audio-', 'aws_s3_bucket': 'example'})
        self.settings.s3_recordings_enabled = True
        external = dict(self.audio, media_url='https://audio-example.s3.amazonaws.com/test.mp3')
        self.http.side_effect = [response(external), response(external)]
        rec.sync()
        with self.assertRaises(UserError):
            rec.action_twilio_release_audio()
        self.assertFalse(rec.media_url or rec._get_media_src(False))

    def test_voicemail_removal_clears_player(self):
        remote = dict(self.audio, source='RecordVerb')
        rec = self._record(True, source='RecordVerb')
        self.assertEqual(self.call.voicemail_url, self.url)
        self.assertFalse(self.call.recording_widget)
        self.settings.twilio_delete_recordings = True
        self.http.side_effect = [response(remote), response(status=204)]
        rec.action_twilio_remove_audio()
        self.assertTrue(self.http.call_args.args[1].endswith('/Accounts/%s/Recordings/%s.json' % (self.account, self.sid)))
        self.assertFalse(self.call.voicemail_url or rec.media_url)
