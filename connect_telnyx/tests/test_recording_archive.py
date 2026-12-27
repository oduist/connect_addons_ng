from io import BytesIO
from unittest.mock import patch
from uuid import uuid4

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from ..models import gcs
from .common import TelnyxTestCommon


class MissingObject(ValueError):
    code = 404


class Blob:
    def __init__(self):
        self.data = b''
        self.metadata = {}
        self.generation = None

    def upload_from_string(self, data, *, content_type, if_generation_match, **kwargs):
        assert if_generation_match == 0
        if self.generation:
            raise ValueError('Object already exists')
        self.size = len(data)
        self.data = data
        self.content_type = content_type
        self.generation = 123

    def reload(self, **kwargs):
        if not self.generation:
            raise MissingObject()

    def download_as_bytes(self, *, if_generation_match, **kwargs):
        if self.generation != if_generation_match:
            raise ValueError('Wrong generation')
        return self.data

    def delete(self, *, if_generation_match, **kwargs):
        if self.generation != if_generation_match:
            raise ValueError('Wrong generation')
        self.data = b''
        self.generation = None


@tagged('post_install', '-at_install')
class TestRecordingArchive(TelnyxTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo().search([], limit=1)
        cls.settings.write({'transcript_calls': False, 'delete_recording_after_transcription': False,
                            'telnyx_archive_enabled': False, 'telnyx_archive_cleanup': False,
                            'telnyx_archive_project': 'example-project', 'telnyx_archive_bucket': 'co-one-bucket'})
        cls.other = cls.env['res.company'].create({'name': 'Second storage company'})
        cls.actor = cls._create_web_phone_user('archive_reader')
        cls.call = cls.env['connect.call'].create({
            'caller': '+12025550000', 'called': '+12025551111', 'status': 'completed',
            'direction': 'incoming', 'telnyx_logged': True, 'answered_user': cls.actor.user.id,
        })
        cls.channel = cls.env['connect.channel'].create({
            'call': cls.call.id, 'sid': 'v3:archive', 'status': 'completed', 'called_user': cls.actor.user.id,
            'caller': cls.call.caller, 'called': cls.call.called, 'technical_direction': 'inbound',
        })
        cls.recordings = cls.env['connect.recording']

    def setUp(self):
        super().setUp()
        self.blob = Blob()
        self.cloud = self.startPatcher(patch.object(gcs, '_blob', return_value=self.blob))
        self.rid = str(uuid4())
        self.rec = self.recordings.create({
            'call': self.call.id, 'channel': self.channel.id, 'call_sid': self.channel.sid,
            'sid': self.rid, 'telnyx_recording_id': self.rid, 'telnyx_callback_key': self.rid,
            'called_user': self.actor.user.id, 'status': 'completed', 'media_url': 'https://stale.invalid',
        })
        self.content = b'ID3' + b'abc' * 52
        self.real_source = type(self.rec)._archive_source
        self.media = self.startPatcher(patch.object(
            type(self.rec), '_archive_source', return_value=(self.content, 'audio/mpeg')))

    def verify(self):
        self.settings.action_telnyx_verify_archive()
        self.assertTrue(self.settings.telnyx_archive_verified)
        self.assertIsNone(self.blob.generation)
        self.settings.telnyx_archive_enabled = True
        self.cloud.reset_mock()

    def queue(self):
        self.verify()
        self.rec._queue_telnyx_archive()
        self.cloud.assert_not_called()
        self.assertEqual(self.rec.telnyx_archive_state, 'pending')

    def test_company_target_requires_verification(self):
        self.rec._queue_telnyx_archive()
        self.assertFalse(self.rec.telnyx_archive_state)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.settings.telnyx_archive_enabled = True
        with self.assertRaises(AccessError):
            self.settings.with_user(self.actor.user).action_telnyx_verify_archive()
        self.verify()
        other_settings = self.settings.with_company(self.other)
        self.assertFalse(other_settings.telnyx_archive_enabled)
        self.assertFalse(other_settings.telnyx_archive_project)
        self.assertFalse(other_settings.telnyx_archive_verified)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.settings.telnyx_archive_bucket = 'different-bucket'
        self.settings.telnyx_archive_enabled = False
        self.settings.telnyx_archive_bucket = 'different-bucket'
        self.assertFalse(self.settings.telnyx_archive_verified)

    def test_copy_playback_retry_and_explicit_deletion(self):
        self.queue()
        self.rec._cron_telnyx_archive()
        self.assertEqual(self.rec.telnyx_archive_state, 'stored')
        self.assertEqual(self.rec.telnyx_archive_object['generation'], '123')
        viewer = self.rec.with_user(self.actor.user)
        self.assertEqual(viewer._get_media_src(False), '/telnyx/recording/%d/audio' % self.rec.id)
        stream = BytesIO()
        viewer._fetch_media_to(stream)
        self.assertEqual(stream.getvalue(), self.content)
        with self.assertRaises(AccessError):
            viewer.action_telnyx_remove_archive()
        with self.assertRaises(AccessError):
            self.rec.write({'telnyx_archive_object': {}})
        with self.assertRaises(UserError):
            self.rec.unlink()
        self.blob.data = b'wrong'
        self.assertFalse(viewer._archive_audio())
        self.blob.data = self.content
        self.rec.action_telnyx_remove_archive()
        self.blob.generation = 888
        self.rec._cron_telnyx_archive()
        self.assertEqual(self.rec.telnyx_archive_state, 'blocked')
        self.assertEqual(self.blob.data, self.content)
        self.blob.generation = 123
        self.rec.action_telnyx_retry_archive()
        self.rec._cron_telnyx_archive()
        self.assertEqual(self.rec.telnyx_archive_state, 'removed')
        self.assertFalse(self.blob.data)
        self.assertEqual(viewer._get_media_src(True), '/connect/recording/%d' % self.rec.id)
        self.assertEqual(self.rec.telnyx_recording_id, self.rid)

    def test_failed_storage_safe_error_and_recovery(self):
        self.queue()
        with patch.object(gcs, 'put', side_effect=ValueError('https://private.invalid/?key=secret')):
            self.rec._cron_telnyx_archive()
        self.assertEqual(self.rec.telnyx_archive_state, 'failed')
        self.assertNotIn('secret', self.rec.telnyx_archive_error)
        name = self.rec.telnyx_archive_object['name']
        self.rec.action_telnyx_retry_archive()
        self.rec._cron_telnyx_archive()
        self.assertEqual(self.rec.telnyx_archive_state, 'stored')
        self.assertEqual(self.rec.telnyx_archive_object['name'], name)
        self.assertNotIn(self.call.caller, name)
        self.assertNotIn(self.rid, name)

    def test_failed_copy_can_be_removed_and_deleted(self):
        for uploaded in (False, True):
            with self.subTest(uploaded=uploaded):
                rid = str(uuid4())
                rec = self.rec.copy({
                    'call': self.call.id, 'channel': self.channel.id, 'call_sid': self.channel.sid,
                    'telnyx_recording_id': rid, 'telnyx_callback_key': rid, 'status': 'completed'})
                self.verify()
                rec._queue_telnyx_archive()
                with patch.object(gcs, 'put', side_effect=ValueError()):
                    rec._cron_telnyx_archive()
                self.assertEqual(rec.telnyx_archive_state, 'failed')
                self.assertFalse(rec.telnyx_archive_object.get('generation'))
                if uploaded:
                    self.blob.upload_from_string(self.content, content_type='audio/mpeg', if_generation_match=0)
                with self.assertRaises(UserError):
                    rec.unlink()
                rec.action_telnyx_remove_archive()
                rec._cron_telnyx_archive()
                self.assertEqual(rec.telnyx_archive_state, 'removed')
                self.assertFalse(self.blob.data)
                rec.unlink()
                self.assertFalse(rec.exists())
                self.settings.telnyx_archive_enabled = False

    def test_neutralized_or_changed_destination_cannot_export(self):
        self.queue()
        self.env['ir.config_parameter'].sudo().set_param('database.is_neutralized', True)
        self.rec._cron_telnyx_archive()
        self.assertEqual(self.rec.telnyx_archive_state, 'failed')
        self.media.assert_not_called()
        self.cloud.assert_not_called()
        with self.assertRaises(UserError):
            self.rec.action_telnyx_retry_archive()

    def test_exclude_voicemail_ai_and_unassigned(self):
        self.verify()
        self.rec.source = 'telnyx-ai'
        self.rec._queue_telnyx_archive()
        self.assertFalse(self.rec.telnyx_archive_state)
        self.rec.source = 'call'
        self.call.telnyx_mailbox_sid = self.channel.sid
        self.rec._queue_telnyx_archive()
        self.assertFalse(self.rec.telnyx_archive_state)
        self.call.telnyx_mailbox_sid = False
        self.call.answered_user = False
        self.rec.called_user = False
        self.assertEqual(self.rec.company_id, self.channel.called_user.company_id)
        self.channel.called_user = False
        self.assertFalse(self.rec.company_id)
        self.rec._queue_telnyx_archive()
        self.assertFalse(self.rec.telnyx_archive_state)

    def test_transcription_deletion_needs_both_switches(self):
        self.queue()
        self.rec._cron_telnyx_archive()
        self.rec.transcript = 'Retain the transcript on the call.'
        self.settings.delete_recording_after_transcription = True
        self.rec._delete_after_successful_transcription()
        self.assertEqual(self.rec.telnyx_archive_state, 'stored')
        self.settings.telnyx_archive_cleanup = True
        self.rec._delete_after_successful_transcription()
        self.assertEqual(self.rec.telnyx_archive_state, 'removing')
        self.rec._cron_telnyx_archive()
        self.assertTrue(self.rec.telnyx_media_purged)
        self.assertFalse(self.rec.media_url)
        self.assertFalse(self.blob.data)
        self.assertEqual(self.call.transcript, 'Retain the transcript on the call.')

    def test_cleanup_rechecks_analysis_before_deleting_archive(self):
        self.queue()
        self.rec._cron_telnyx_archive()
        self.settings.write({'delete_recording_after_transcription': True, 'telnyx_archive_cleanup': True})
        for change in ({'transcript': False}, {'transcription_error': 'Failed'}, {'transcription_pending': True}):
            self.rec.write({'transcript': 'First result', 'transcription_error': False,
                            'transcription_pending': False})
            self.rec._delete_after_successful_transcription()
            self.assertEqual(self.rec.telnyx_archive_state, 'removing')
            self.rec.write(change)
            self.rec._cron_telnyx_archive()
            self.assertTrue(self.rec.exists())
            self.assertEqual(self.rec.telnyx_archive_state, 'stored')
            self.assertFalse(self.rec.telnyx_archive_purge)
            self.assertEqual(self.blob.data, self.content)

    def test_existing_object_recovered_only_with_same_bytes(self):
        target = {'project': 'example-project', 'bucket': 'co-one-bucket', 'name': 'opaque'}
        original = gcs.put(target, self.content, 'audio/mpeg')
        self.assertEqual(gcs.put(target, self.content, 'audio/mpeg'), original)
        with self.assertRaises(ValueError):
            gcs.put(target, b'A' * len(self.content), 'audio/mpeg')
        self.assertEqual(self.blob.data, self.content)

    def test_archive_cannot_follow_record_across_companies(self):
        self.queue()
        self.rec._cron_telnyx_archive()
        self.call.routing_company_id = self.other
        self.assertFalse(self.rec._archive_audio())
        with self.assertRaises(UserError):
            self.rec.action_telnyx_remove_archive()
        self.assertEqual(self.blob.data, self.content)

    def test_archive_requires_exact_telnyx_channel(self):
        response = {'data': {'id': self.rid, 'status': 'completed', 'call_control_id': 'v3:not-the-channel',
                             'download_urls': {'mp3': 'https://private.invalid/a'}}}
        with patch.object(type(self.settings), '_telnyx_api_request', return_value=response), \
                patch('requests.get') as fetch:
            with self.assertRaises(UserError):
                self.real_source(self.rec)
            fetch.assert_not_called()

            response['data']['call_control_id'] = self.channel.sid
            for obj in (response, response['data'], response['data']['download_urls']):
                obj['errors'] = ['unconfirmed']
                with self.assertRaises(UserError):
                    self.real_source(self.rec)
                obj.pop('errors')
                fetch.assert_not_called()
            stream = fetch.return_value.__enter__.return_value
            stream.status_code = 200
            stream.headers = {}
            stream.iter_content.return_value = [b'AUDIO']
            self.assertEqual(self.real_source(self.rec), (b'AUDIO', 'audio/mpeg'))

    def test_private_archive_cleanup_keeps_restricted_results(self):
        self.settings.telnyx_private_analysis = True
        self.rid = str(uuid4())
        self.rec = self.recordings.create({
            'call': self.call.id, 'channel': self.channel.id, 'call_sid': self.channel.sid,
            'sid': self.rid, 'telnyx_recording_id': self.rid, 'telnyx_callback_key': self.rid,
            'called_user': self.actor.user.id, 'status': 'completed', 'media_url': '/connect/recording/1',
        })
        self.queue()
        self.rec._cron_telnyx_archive()
        self.rec.transcript = 'Only visible to the recording owner and admins.'
        self.settings.delete_recording_after_transcription = True
        self.settings.telnyx_archive_cleanup = True
        self.rec._delete_after_successful_transcription()
        self.assertEqual(self.rec.telnyx_archive_state, 'removing')
        self.rec._cron_telnyx_archive()
        self.assertFalse(self.blob.data)
        self.assertTrue(self.rec.telnyx_media_purged)
        self.assertFalse(self.rec.media_url)
        self.assertTrue(self.rec.transcript)
        self.assertFalse(self.call.transcript)
