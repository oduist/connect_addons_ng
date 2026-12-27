from odoo.addons.connect import compat
from contextlib import nullcontext
from datetime import timedelta
import io
from types import SimpleNamespace
from unittest.mock import MagicMock

from odoo import fields, release
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.tools.safe_eval import safe_eval
from odoo.addons.connect.compat import binary_content, binary_value

from .common import AsteriskTestCommon


class Bucket:
    def __init__(self):
        self.objects = {}
        self.corrupt = False

    def put_object(self, **kw):
        self.objects[kw['Key']] = kw['Body']
        return dict(VersionId='v1')

    def get_object(self, **kw):
        assert kw['VersionId'] == 'v1'
        audio = self.objects[kw['Key']]
        if self.corrupt:
            audio = b'X' + audio[1:]
        return dict(ContentLength=len(audio), Body=io.BytesIO(audio))

    def delete_object(self, **kw):
        assert kw['VersionId'] == 'v1'
        del self.objects[kw['Key']]


@tagged('post_install', '-at_install', 'connect_asterisk')
class TestRecordingArchive(AsteriskTestCommon):
    def setUp(self):
        super().setUp()
        self.s = self.Settings.sudo().search([], limit=1)
        self.s.asterisk_managed = True
        self.store = self.env.ref('connect_asterisk.pbx_storage')
        self.items = self.env['connect.asterisk.archive'].sudo()
        self.user = new_test_user(self.env, login='storageuser', groups='base.group_user,connect.group_user')
        self.other = new_test_user(self.env, login='otherstorageuser', groups='base.group_user,connect.group_user')
        self.wav = b'RIFFtest'
        self.rec = self.env['connect.recording'].create(dict(source='asterisk', called_user=self.user.id,
                                                               recording_attachment=binary_value(self.wav)))
        self.config = dict(enabled=True, endpoint='https://storage.example.org:9443', bucket='example-audio',
                           access_key='test', new_secret='fake-test-secret', keep_local=False, retention_days=30)
        self.client = Bucket()
        self.patch(type(self.store), '_client', lambda _: nullcontext(self.client))

    def test_recording_rule_during_core_upgrade(self):
        # The installed rule is read while the core registry still lacks our fields.
        rule = self.env.ref('connect_asterisk.rule_pbx_recording_participants')
        other = self.env['connect.recording'].create({'source': 'other', 'called_user': self.user.id})
        records = self.rec | other
        for available in (set(), {'asterisk_scope'}, {'asterisk_link_pending'}):
            user = SimpleNamespace(id=self.user.id, has_group=lambda group: False,
                                   env={'connect.recording': available})
            domain = safe_eval(rule.domain if release.version_info[0] >= 20 else rule.domain_force, {'user': user})
            self.assertEqual(records.filtered_domain(domain), other)
        # Once the full model is registered, the live rule checks the answering user.
        self.rec.write({'asterisk_scope': 'answerer'})
        self.assertTrue(compat.has_access(self.rec.with_user(self.user), 'read'))
        self.assertFalse(compat.has_access(self.rec.with_user(self.other), 'read'))
        self.rec.write({'asterisk_link_pending': True})
        self.assertFalse(compat.has_access(self.rec.with_user(self.user), 'read'))
        self.rec.write({'asterisk_link_pending': False})
        self.assertTrue(compat.has_access(self.rec.with_user(self.user), 'read'))
        self.rec.write({'asterisk_scope': 'private'})
        self.assertFalse(compat.has_access(self.rec.with_user(self.user), 'read'))

    def test_explicit_opt_in_and_access(self):
        self.items._enqueue(self.rec)
        self.assertFalse(self.rec._archive_entry())
        self.store.write(self.config)
        self.assertFalse(self.store.read(['new_secret'])[0]['new_secret'])
        self.assertTrue(self.store.configured)
        self.store.action_test()
        self.assertFalse(self.client.objects)
        for func in [lambda: self.store.with_user(self.user).read(['access_key']),
                     lambda: self.store.with_user(self.user).write(dict(enabled=False)),
                     lambda: self.items.with_user(self.user).search([]),
                     lambda: self.store.with_user(self.user).action_process(),
                     lambda: self.store.with_user(self.user).action_test()]:
            with self.assertRaises(AccessError):
                func()
        for change in [dict(endpoint='http://archive.test'), dict(endpoint='https://a@b.test/'),
                       dict(endpoint='https://archive.test:99999'), dict(region='eu-west-1', new_secret=False),
                       dict(ca_pem='invalid'), dict(retention_days=-1), dict(bucket='../../other')]:
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.store.write(dict(self.config, **change))
        self.s.asterisk_managed = False
        self.items._enqueue(self.rec)
        self.assertFalse(self.rec._archive_entry())

    def test_readback_failure_recovery_and_retention(self):
        self.store.write(self.config)
        self.items._enqueue(self.rec)
        item = self.rec._archive_entry()
        self.assertEqual(item.state, 'pending')
        self.client.corrupt = True
        self.items._process()
        self.assertEqual(item.state, 'failed')
        self.assertFalse(self.client.objects)
        self.assertEqual(binary_content(self.rec.recording_attachment), self.wav)
        self.assertTrue(item.retry_at)
        item.retry_at = False
        self.client.corrupt = False
        self.items._process()
        self.assertEqual(item.state, 'ready')
        self.assertFalse(item.local_copy)
        self.assertFalse(self.rec.recording_attachment)
        self.assertEqual(item.version, 'v1')
        with self.assertRaises(ValidationError):
            self.store.write(dict(bucket='different', new_secret='fake-new-key'))
        with self.assertRaises(AccessError):
            item.with_user(self.user).action_restore()
        self.assertEqual(self.rec.with_user(self.user)._get_media_src(False),
                         '/connect/asterisk/recording/%d' % self.rec.id)
        with self.assertRaises(AccessError):
            self.rec.with_user(self.other).read(['recording_widget'])
        output = io.BytesIO()
        self.rec.with_user(self.user)._fetch_media_to(output)
        self.assertEqual(output.getvalue(), self.wav)
        self.client.corrupt = True
        with self.assertRaises(ValidationError):
            item.action_restore()
        self.assertFalse(self.rec.recording_attachment)
        self.client.corrupt = False
        item.action_restore()
        self.assertTrue(item.local_copy)
        self.assertEqual(binary_content(self.rec.recording_attachment), self.wav)
        self.assertTrue(item.restored_at)
        item.expires_at = fields.Datetime.now() - timedelta(seconds=1)
        self.items._process()
        self.assertEqual(item.state, 'expired')
        self.assertFalse(self.client.objects)
        self.assertFalse(self.rec.recording_attachment)
        self.assertFalse(self.rec._get_media_src(False))
        with self.assertRaises(ValidationError):
            self.rec.action_fetch_from_asterisk()

    def test_transcribe_verified_remote_only_audio_before_expiry(self):
        self.store.write(self.config)
        self.items._enqueue(self.rec)
        self.items._process()
        self.assertFalse(self.rec.recording_attachment)
        self.Settings.set_param('openai_api_key', 'test-key')
        client = MagicMock()
        self.patch(type(self.Settings), 'get_openai_client', lambda _: client)
        received = []

        def transcribe(**kw):
            received.append(kw['file'].read())
            return SimpleNamespace(duration=1, segments=[SimpleNamespace(start=0, text='Hello')])

        client.audio.transcriptions.create.side_effect = transcribe
        self.rec.get_transcript()
        self.assertEqual(received, [self.wav])
        self.assertIn('Hello', self.rec.transcript)
        self.assertFalse(self.rec.recording_attachment)
        self.rec._archive_entry().expires_at = fields.Datetime.now() - timedelta(seconds=1)
        with self.assertRaises(ValidationError):
            self.rec.get_transcript()
        client.audio.transcriptions.create.assert_called_once()

    def test_unverified_expiry_keeps_source_and_does_not_starve_other_work(self):
        self.store.write(self.config)
        self.items._enqueue(self.rec)
        overdue = self.rec._archive_entry()
        overdue.expires_at = fields.Datetime.now() - timedelta(days=1)
        other = self.env['connect.recording'].create(dict(
            source='asterisk', called_user=self.user.id, recording_attachment=binary_value(self.wav)))
        self.items._enqueue(other)
        current = other._archive_entry()
        self.items._process(limit=1)
        self.assertEqual(overdue.state, 'failed')
        self.assertFalse(overdue.retry_at)
        self.assertIn('Retention', overdue.error)
        self.items._process(limit=1)
        self.assertEqual(current.state, 'ready')
        current.expires_at = fields.Datetime.now() - timedelta(seconds=1)
        self.items._process(limit=1)
        self.assertEqual(current.state, 'expired')
        self.assertFalse(self.client.objects)
        self.assertEqual(binary_content(self.rec.recording_attachment), self.wav)
        self.assertEqual(overdue.state, 'failed')
        self.rec.unlink()
        self.items._process()
        self.assertEqual(overdue.state, 'expired')

    def test_private_transcription_keeps_results_and_retires_both_audio_copies(self):
        self.store.write(dict(self.config, keep_local=True))
        self.items._enqueue(self.rec)
        item = self.rec._archive_entry()
        self.items._process()
        self.assertTrue(self.client.objects)
        self.rec.write({'asterisk_scope': 'answerer', 'transcript': 'Private audio'})
        self.assertTrue(self.rec._remove_processed_audio())
        self.assertFalse(self.rec.recording_attachment)
        self.assertTrue(self.rec.asterisk_audio_removed)
        self.assertEqual(self.rec.transcript, 'Private audio')
        self.assertFalse(item.recording_id)
        self.items._process()
        self.assertFalse(self.client.objects)
        self.assertEqual(item.state, 'expired')
        with self.assertRaises(ValidationError):
            self.rec.action_fetch_from_asterisk()

    def test_expiry_continues_after_new_uploads_are_disabled(self):
        self.store.write(self.config)
        self.items._enqueue(self.rec)
        item = self.rec._archive_entry()
        self.store.enabled = False
        self.items._process()
        self.assertEqual(item.state, 'pending')
        self.store.enabled = True
        self.items._process()
        self.assertEqual(item.state, 'ready')
        self.store.enabled = False
        self.items._process()
        self.assertEqual(item.state, 'ready')
        item.expires_at = fields.Datetime.now() - timedelta(seconds=1)
        self.items._process()
        self.assertEqual(item.state, 'expired')
        self.assertFalse(self.client.objects)

    def test_backup_copy_and_recording_deletion(self):
        self.store.write(dict(self.config, keep_local=True, retention_days=0))
        self.items._enqueue(self.rec)
        item = self.rec._archive_entry()
        self.items._process()
        self.assertEqual(item.state, 'ready')
        self.assertFalse(item.expires_at)
        self.assertEqual(binary_content(self.rec.recording_attachment), self.wav)
        self.rec.unlink()
        compat.invalidate_recordset(item)
        self.items._process()
        self.assertFalse(self.client.objects)
        self.assertEqual(item.state, 'expired')
