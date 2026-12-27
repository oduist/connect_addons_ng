from unittest.mock import patch
from uuid import uuid4

from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from .voice_profile_http import ProfileCommon


@tagged('at_install', '-post_install')
class TestBatchTranscription(ProfileCommon):
    def setUp(self):
        super().setUp()
        self.profile = self._save(self._profile('Transcription', conversation_configuration='conv_configuration_one'))
        self.records = self.env['connect.recording']

    def _audio(self, **kw):
        rec = self._record(**kw)
        self.http.side_effect = self.service
        rec.write({'twilio_batch_profile': self.profile.id, 'twilio_batch_note': 'Approved 13'})
        return rec

    def _job(self, **changes):
        item = dict(accountId=self.account, id='voice_transcription_' + uuid4().hex[:26],
                    transcriptionConfigurationId=self.profile.remote_id, sourceId=self.sid, status='RUNNING')
        item.update(changes)
        self.service.jobs[item['id']] = item
        return item

    def test_submit_poll_and_signed_result_only_once(self):
        rec = self._audio()
        with self.assertRaises(AccessError):
            rec.with_user(self.owner).action_twilio_start_batch()
        rec.action_twilio_start_batch()
        self.assertEqual(rec.twilio_batch_state, 'pending')
        _, _, data, _, headers = self.service.requests[-1]
        self.assertEqual(data['sourceId'], self.sid)
        self.assertNotIn('mediaUrl', data)
        self.assertTrue(headers['Idempotency-Key'])
        with self.assertRaises(UserError):
            rec.action_twilio_start_batch()
        with self.assertRaises(UserError):
            rec.transcribe_recording('fixture', 'fixture')
        job = self.service.jobs[rec.twilio_batch_job]
        job['status'] = 'RUNNING'
        rec.action_twilio_refresh_batch()
        self.assertEqual(rec.twilio_batch_state, 'running')
        event = dict(job, status='completed',
                     sentences=[dict(sentenceIndex=2, audioChannelIndex=2, text='Yes.'),
                                dict(sentenceIndex=1, audioChannelIndex=1, text='Ready?')])
        self.assertFalse(self.records._twilio_batch_callback(dict(event, id='voice_transcription_other')))
        self.assertTrue(self.records._twilio_batch_callback(event))
        self.assertTrue(self.records._twilio_batch_callback(dict(event, sentences=[])))
        rec.action_twilio_refresh_batch()
        self.assertEqual(rec.twilio_batch_state, 'text')
        self.assertEqual(self.call.transcript, '[1] Ready?\n[2] Yes.')
        self.assertTrue(rec._summary_only())
        self.assertEqual(sum(m == 'POST' and p.startswith('/v3/') for m, p, *_ in self.service.requests), 1)

    def test_external_recording_requires_consent_and_matching_location(self):
        self.settings.write({'aws_s3_bucket_prefix': 'fixture-', 'aws_s3_bucket': 'recordings',
                             'aws_region': 'us-east-1', 's3_recordings_enabled': True, 's3_retention_days': 0})
        url = 'https://fixture-recordings.s3.us-east-1.amazonaws.com/private/sample.mp3'
        rec = self._audio(media_url=url)
        with self.assertRaises(AccessError):
            rec.action_twilio_start_batch()
        self.settings.twilio_batch_s3 = True
        signed = url + '?X-Amz-Signature=private'
        with patch.object(type(self.settings), '_get_s3_client') as get:
            get.return_value.head_object.return_value = {'ContentLength': 4000}
            get.return_value.generate_presigned_url.return_value = signed
            rec.action_twilio_start_batch()
            self.assertEqual(get.return_value.generate_presigned_url.call_args.kwargs['ExpiresIn'], 3600)
        data = self.service.requests[-1][2]
        self.assertEqual(data['mediaUrl'], signed)
        self.assertNotIn('sourceId', data)
        self.assertEqual(len(data['participants']), 2)
        self.assertNotIn('private', rec.twilio_batch_media_ref)
        event = dict(self.service.jobs[rec.twilio_batch_job], status='failed',
                     error={'code': 17524, 'message': signed})
        with self.assertRaises(UserError):
            self.records._twilio_batch_callback(dict(event, mediaUrl=url))
        self.records._twilio_batch_callback(event)
        self.assertEqual(rec.twilio_batch_error, '17524')
        self.assertEqual(rec.twilio_batch_state, 'failed')
        self.assertFalse(rec.transcript)

    def test_timeout_recovers_by_recording_across_pages(self):
        rec = self._audio()
        self.service.after_post = True
        rec.action_twilio_start_batch()
        self.assertEqual(rec.twilio_batch_state, 'uncertain')
        with self.assertRaises(UserError):
            rec.action_twilio_start_batch()
        self.service.next_page = True
        rec.action_twilio_refresh_batch()
        self.assertEqual(rec.twilio_batch_state, 'pending')
        self.assertEqual(self.service.requests[-1][3], {'pageSize': 50, 'sourceId': self.sid, 'pageToken': 'second'})

    def test_rejected_job_can_be_corrected(self):
        rec = self._audio()
        self.service.batch_error = (400, 17533)
        with self.assertRaisesRegex(UserError, r'rejected the transcription \(17533\)'):
            rec.action_twilio_start_batch()
        self.assertFalse(rec.twilio_batch_state or rec.twilio_batch_config or rec._uses_provider_transcript())
        self.service.batch_error = None
        rec.action_twilio_start_batch()
        self.assertEqual(rec.twilio_batch_state, 'pending')

    def test_idempotency_conflict_stays_unconfirmed(self):
        rec = self._audio()
        self.service.batch_error = (422, 17534)
        rec.action_twilio_start_batch()
        self.assertEqual(rec.twilio_batch_state, 'uncertain')

    def test_automatic_capture_never_enqueues_core_recognition(self):
        self.settings.write({'transcript_calls': True, 'twilio_batch_mode': 'expect'})
        rec = self._audio()
        self.assertFalse(rec.transcription_pending)
        self.assertTrue(rec._summary_only())
        with self.assertRaises(AccessError):
            rec.action_twilio_start_batch()
        self._job()
        self._job()
        with self.assertRaises(UserError):
            rec.action_twilio_refresh_batch()
        rec.twilio_batch_lookup = next(iter(self.service.jobs))
        rec.action_twilio_refresh_batch()
        self.assertTrue(rec.twilio_batch_job)

    def test_held_recording_keeps_metadata_but_no_sentences(self):
        self.settings.write({'twilio_require_redaction': True, 'twilio_batch_mode': 'expect'})
        rec = self._audio()
        event = self._job(status='completed', sentences=[dict(sentenceIndex=1, text='sensitive')])
        self.assertTrue(self.records._twilio_batch_callback(event))
        self.assertEqual(rec.twilio_batch_state, 'completed')
        self.assertFalse(rec.transcript or self.call.transcript)
        with self.assertRaises(UserError):
            rec.action_twilio_recover_text()

    def test_quarantined_or_pending_never_submits(self):
        rec = self._audio()
        rec.transcription_pending = True
        with self.assertRaises(UserError):
            rec.action_twilio_start_batch()
        rec.write({'transcription_pending': False, 'twilio_audio_state': 'review'})
        with self.assertRaises(UserError):
            rec.action_twilio_start_batch()
        self.assertFalse(self.service.jobs)

    def test_conversation_recovery_rejects_mixed_audio(self):
        rec = self._audio()
        rec.action_twilio_start_batch()
        job = self.service.jobs[rec.twilio_batch_job]
        conv = 'conv_conversation_' + uuid4().hex[:26]
        job.update(status='COMPLETED', conversationId=conv)
        row = dict(id='one', accountId=self.account, conversationId=conv, resourceId=job['id'] + ':1',
                   channelId=self.leg_sid, content={'type': 'TRANSCRIPTION', 'text': 'Confirmed.'})
        self.service.speech = [row, dict(row, id='two', resourceId='other')]
        with self.assertRaises(UserError):
            rec.action_twilio_recover_text()
        self.assertFalse(rec.transcript)
        self.service.speech[1].update(content={'type': 'TEXT', 'text': 'Excluded'})
        rec.action_twilio_recover_text()
        self.assertEqual(rec.transcript, 'Confirmed.')
        self.assertEqual(self.call.transcript, rec.transcript)
