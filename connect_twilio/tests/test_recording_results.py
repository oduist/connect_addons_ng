from unittest.mock import patch
from uuid import uuid4

from odoo.exceptions import AccessError, UserError
from odoo.tests import HttpCase, new_test_user, tagged

from ..controllers import recording_results
from ..models.twilio_api import TwilioTransport
from ..models.voice_download import voice_download
from .audio_common import AudioCommon
from .common import response


def key(prefix):
    return prefix + uuid4().hex


def addon(account, recording):
    result = dict(account_sid=account, sid=key('XR'), reference_sid=recording, status='completed')
    payload = dict(account_sid=account, sid=key('XH'), reference_sid=recording, add_on_result_sid=result['sid'],
                   content_type='application/json')
    return result, payload


@tagged('at_install', '-post_install')
class TestRecordingResults(AudioCommon):
    def setUp(self):
        super().setUp()
        self.rec = self._record()
        self.text = dict(sid=key('TR'), account_sid=self.account, recording_sid=self.sid,
                         transcription_text='The customer asked for a callback.', status='completed')
        self.result, self.data = addon(self.account, self.sid)
        self.rec.write({'twilio_legacy_sid': self.text['sid'], 'twilio_result_sid': self.result['sid'],
                        'twilio_payload_sid': self.data['sid']})
        self.http.reset_mock()

    def _import_remove(self, account):
        self.rec.twilio_legacy_account = account
        records = [self.text]
        if account:
            records.append(dict(self.text, recording_sid=key('RE'), sid=key('TR')))
        self.http.side_effect = [response({'transcriptions': records}), response(self.text),
                                 response(self.text), response(self.text), response(status=204)]
        self.rec.action_twilio_list_transcripts()
        self.assertIn(self.text['sid'], self.rec.twilio_legacy_log)
        if account:
            self.assertNotIn(records[1]['sid'], self.rec.twilio_legacy_log)
        self.assertNotIn(self.text['transcription_text'], self.rec.twilio_legacy_log)
        self.rec.action_twilio_import_transcript()
        self.assertEqual(self.rec.twilio_text_source, 'legacy')
        self.assertTrue(self.rec._summary_only())
        self.assertEqual(self.call.transcript, self.text['transcription_text'])
        with self.assertRaises(UserError):
            self.rec.action_twilio_import_transcript()
        with self.assertRaises(AccessError):
            self.rec.action_twilio_delete_transcript()
        self.settings.twilio_delete_audio_results = True
        self.rec.action_twilio_delete_transcript()
        self.assertEqual(self.http.call_args.args[0], 'DELETE')
        self.assertEqual('/Recordings/' in self.http.call_args.args[1], not account)
        self.assertEqual(self.rec.transcript, self.text['transcription_text'])

    def test_second_pages_preserve_the_scope(self):
        root = '/2010-04-01/Accounts/' + self.account + '/'
        recording = 'Recordings/' + self.sid + '/'
        payloads = recording + 'AddOnResults/' + self.result['sid'] + '/Payloads'
        for path, key_name, item, action in (
                ('Recordings', 'recordings', self.audio, self.call.action_twilio_recover_audio),
                (recording + 'Transcriptions', 'transcriptions', self.text, self.rec.action_twilio_list_transcripts),
                ('Transcriptions', 'transcriptions', self.text, self.rec.action_twilio_list_transcripts),
                (recording + 'AddOnResults', 'add_on_results', self.result, self.rec.action_twilio_list_results),
                (payloads, 'payloads', self.data, self.rec.action_twilio_list_payloads)):
            self.rec.twilio_legacy_account = path == 'Transcriptions'
            link = root + path + '.json?Page=1&PageToken=second'
            before = [response(self.result)] if path == payloads else []
            after = [response(dict(self.audio, track='both'))] if path == 'Recordings' else []
            self.http.side_effect = before + [response({key_name: [], 'next_page_uri': link}),
                                              response({key_name: [item]})] + after
            action()
            next_page = self.http.call_args_list[-1 - len(after)]
            self.assertTrue(next_page.args[1].endswith(root + path + '.json'))
            self.assertEqual(next_page.kwargs['params']['PageToken'], 'second')
            if path == 'Recordings':
                self.assertEqual(next_page.kwargs['params']['CallSid'], self.leg_sid)

    def test_scoped_recording_transcripts(self):
        self._import_remove(False)

    def test_account_transcripts_are_filtered(self):
        self._import_remove(True)

    def test_reject_foreign_text_and_pending_analysis(self):
        self.http.side_effect = [response(dict(self.text, recording_sid=key('RE'))), response(self.text)]
        with self.assertRaises(UserError):
            self.rec.action_twilio_import_transcript()
        self.rec.transcription_pending = True
        with self.assertRaises(UserError):
            self.rec.action_twilio_import_transcript()
        self.assertFalse(self.call.transcript or self.rec.transcript)

    def test_blocked_audio_results_inaccessible(self):
        for rec in (self.rec.with_user(self.owner), self.rec):
            if rec.env.uid == self.env.uid:
                self.rec.twilio_audio_state = 'review'
            for action in (rec.action_twilio_list_transcripts, rec.action_twilio_import_transcript,
                           rec.action_twilio_download_payload, rec.action_twilio_list_results):
                with self.assertRaises(AccessError):
                    action()
        self.http.assert_not_called()

    def test_addon_results_child_data_and_delete(self):
        url = 'https://files.twilio.com/audio/blob?temporary=private'
        self.http.side_effect = [
            response({'add_on_results': [self.result]}), response(self.result), response({'payloads': [self.data]}),
            response(self.result), response(self.data), response({'redirect_to': url}, 307),
            response(self.result), response(self.data), response(status=204),
            response(self.result), response(status=204)]
        self.rec.action_twilio_list_results()
        self.assertIn(self.result['sid'], self.rec.twilio_result_log)
        self.rec.action_twilio_list_payloads()
        self.assertIn(self.data['sid'], self.rec.twilio_result_log)
        path = self.rec.action_twilio_download_payload()['url']
        self.assertTrue(path.startswith('/twilio/recording/'))
        self.assertNotIn('private', path)
        self.assertEqual(self.rec._twilio_payload_location(self.result['sid'], self.data['sid']), url)
        with self.assertRaises(AccessError):
            self.rec.action_twilio_delete_addon()
        self.settings.twilio_delete_audio_results = True
        self.rec.action_twilio_delete_payload()
        self.assertFalse(self.rec.twilio_payload_sid)
        self.rec.action_twilio_delete_addon()
        self.assertFalse(self.rec.twilio_result_sid)
        deleted = [row.args[1] for row in self.http.call_args_list if row.args[0] == 'DELETE']
        self.assertEqual(len(deleted), 2)
        self.assertTrue(deleted[0].endswith('/Payloads/%s.json' % self.data['sid']))
        self.assertTrue(deleted[1].endswith('/AddOnResults/%s.json' % self.result['sid']))

    def test_mismatched_selection_no_download_or_removal(self):
        self.settings.twilio_delete_audio_results = True
        self.http.side_effect = [response(dict(self.result, reference_sid=key('RE'))),
                                 response(self.result), response(dict(self.data, add_on_result_sid=key('XR')))]
        with self.assertRaises(AccessError):
            self.rec._twilio_payload_location(key('XR'), self.data['sid'])
        with self.assertRaises(UserError):
            self.rec.action_twilio_delete_addon()
        with self.assertRaises(UserError):
            self.rec.action_twilio_delete_payload()
        self.assertEqual([row.args[0] for row in self.http.call_args_list], ['GET'] * 3)

    def test_download_rejects_host_redirect_and_oversize(self):
        with patch('requests.Session') as factory:
            for url in ('http://a.twilio.com/file', 'https://a.twilio.com@other.org/file',
                        'https://a.twilio.com.bad.org/file', 'https://x.s3.amazonaws.com/unsigned'):
                with self.assertRaises(UserError):
                    voice_download(url, 20)
            factory.assert_not_called()
            session = factory.return_value.__enter__.return_value
            reply = session.get.return_value.__enter__.return_value
            url = 'https://audio.s3.us-east-1.amazonaws.com/private?X-Amz-Signature=secret'
            reply.status_code = 301
            with self.assertRaises(UserError):
                voice_download(url, 20)
            reply.status_code = 200
            reply.iter_content.return_value = [b'hello', b'123']
            with self.assertRaises(UserError):
                voice_download(url, 7)
            self.assertEqual(voice_download(url, 8), b'hello123')
            self.assertFalse(session.trust_env or session.get.call_args.kwargs['allow_redirects'])
            self.assertNotIn('auth', session.get.call_args.kwargs)


@tagged('-at_install', 'post_install')
class TestRecordingDownload(HttpCase):
    def test_private_addon_download(self):
        settings = self.env['connect.settings']
        account, leg, sid = key('AC'), key('CA'), key('RE')
        for field, value in {'twilio_auto_sync': False, 'account_sid': account, 'auth_token': 'fixture'}.items():
            settings.set_param(field, value)
        admin = new_test_user(self.env, login='addon-admin', password='local',
                              groups='base.group_user,connect.group_admin')
        user = new_test_user(self.env, login='addon-agent', password='local',
                             groups='base.group_user,connect.group_user')
        call = self.env['connect.call'].create({'caller_user': user.id})
        channel = self.env['connect.channel'].create({'sid': leg, 'twilio_account_sid': account, 'call': call.id})
        result, payload = addon(account, sid)
        rec = self.env['connect.recording'].create({
            'twilio_account_sid': account, 'call_sid': leg, 'channel': channel.id, 'call': call.id,
            'sid': sid, 'twilio_audio_state': 'available', 'twilio_result_sid': result['sid'],
            'twilio_payload_sid': payload['sid']})
        path = rec.action_twilio_download_payload()['url']
        replies = [response(result), response(payload), response({'redirect_to': 'https://files.twilio.com/key'}, 307)]
        with patch.object(TwilioTransport, 'request', side_effect=replies) as http, \
                patch.object(recording_results, 'voice_download', return_value=b'data') as download:
            self.authenticate(user.login, 'local')
            self.assertEqual(self.url_open(path).status_code, 404)
            http.assert_not_called()
            self.authenticate(admin.login, 'local')
            reply = self.url_open(path)
            self.assertEqual(reply.content, b'data')
            self.assertIn('no-store', reply.headers['Cache-Control'])
            self.assertIn('attachment', reply.headers['Content-Disposition'])
            download.assert_called_once()
