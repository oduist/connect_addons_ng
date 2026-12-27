"""Access checks at the HTTP boundary, with only external services stubbed."""
from odoo.addons.connect import compat
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit
from xml.etree import ElementTree

import requests
from werkzeug.wrappers import Request

from odoo.tests import HttpCase, tagged

from ..controllers import mailbox
from ..models import gcs
from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxAudioHttp(TelnyxTestCommon, HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner = cls._create_web_phone_user('tnx_audio_owner').user
        cls.peer = cls._create_web_phone_user('tnx_audio_peer').user
        for user in (cls.owner, cls.peer):
            cls._grant_group(user, 'connect.group_user')
        box = cls.env['connect.telnyx.mailbox'].create({'name': 'Personal', 'owner_id': cls.owner.id})
        message = cls.env['connect.telnyx.voicemail'].create({'mailbox_id': box.id, 'recording_id': 'voice-id'})
        cls.voicemail = f'/telnyx/mailbox/message/{message.id}/audio'
        cls.recording = cls.env['connect.recording'].with_context(skip_transcription=True).create({
            'sid': 'archive-http', 'called_user': cls.owner.id, 'telnyx_recording_id': 'archive-id'})
        cls.archive = f'/telnyx/recording/{cls.recording.id}/audio'

    def setUp(self):
        super().setUp()
        self.api = self.startPatcher(patch.object(type(self.env['connect.settings']), '_telnyx_api_request'))
        self.url = 'https://storage.example.test/audio?signature=temporary'
        self.api.return_value = {'data': {'download_urls': {'wav': self.url}}}
        self.download = self.startPatcher(patch.object(mailbox.requests, 'get'))
        self.remote = self.download.return_value.__enter__.return_value
        self.remote.status_code = 200
        self.cloud = self.startPatcher(patch.object(gcs, 'read'))

    def _stored(self):
        self.recording._archive_write('stored', {'mime': 'audio/mpeg', 'generation': '123'})

    def _assert_audio(self, result, content, mime):
        self.assertEqual(result.content, content)
        self.assertEqual(result.headers['Content-Type'], mime)
        self.assertIn('no-store', result.headers['Cache-Control'])
        self.assertEqual(result.headers['X-Content-Type-Options'], 'nosniff')
        self.assertNotIn('signature=', str(result.headers))

    def test_unrelated_employee_cannot_trigger_storage_access(self):
        self._stored()
        self.authenticate(self.peer.login, self.peer.login)
        for path in (self.voicemail, self.archive):
            self.assertEqual(self.url_open(path).status_code, 404)
        self.api.assert_not_called()
        self.download.assert_not_called()
        self.cloud.assert_not_called()

    def test_archive_range_and_local_fallback_only_for_stored_recordings(self):
        self.authenticate(self.owner.login, self.owner.login)
        self.assertEqual(self.url_open(self.archive).status_code, 404)
        self.cloud.assert_not_called()
        self._stored()
        self.cloud.return_value = b'ID3abcdef'
        response = self.url_open(self.archive, headers={'Range': 'bytes=3-5'})
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.headers['Content-Range'], 'bytes 3-5/9')
        self._assert_audio(response, b'abc', 'audio/mpeg')
        self.cloud.side_effect = TimeoutError()
        fallback = self.url_open(self.archive, allow_redirects=False)
        self.assertEqual(fallback.status_code, 303)
        self.assertEqual(urlsplit(fallback.headers['Location']).path, f'/connect/recording/{self.recording.id}')

    def test_voicemail_rejects_another_recording_or_unconfirmed_link(self):
        self.authenticate(self.owner.login, self.owner.login)
        valid = {'id': 'voice-id', 'download_urls': {'mp3': self.url}}
        for response in ({'data': dict(valid, id='other')}, {'data': dict(valid, errors=['failed'])},
                         {'data': valid, 'error': 'refused'}):
            self.api.return_value = response
            self.assertEqual(self.url_open(self.voicemail).status_code, 404)
        self.download.assert_not_called()

    def test_voicemail_fetches_fresh_link_and_streams_only_the_requested_bytes(self):
        self.authenticate(self.owner.login, self.owner.login)
        self.remote.iter_content.return_value = [b'RI', b'FFabcd']
        response = self.url_open(self.voicemail, headers={'Range': 'bytes=1-4'})
        self.assertEqual(response.status_code, 206)
        self._assert_audio(response, b'IFFa', 'audio/wav')
        self.api.assert_called_once_with('GET', 'recordings/voice-id')
        self.download.assert_called_once_with(self.url, timeout=15, stream=True, allow_redirects=False)
        self.remote.iter_content.return_value = [b'ID3mp3']
        self.api.return_value = {'data': {'id': 'voice-id', 'download_urls': {'mp3': self.url + '2'}}}
        self._assert_audio(self.url_open(self.voicemail), b'ID3mp3', 'audio/mpeg')
        self.assertEqual(self.download.call_args.args[0], self.url + '2')

    def test_voicemail_rejects_insecure_redirect_empty_oversize_and_interrupted_downloads(self):
        self.authenticate(self.owner.login, self.owner.login)
        self.api.return_value = {'download_urls': {'mp3': 'http://example.test/unsafe'}}
        self.assertEqual(self.url_open(self.voicemail).status_code, 404)
        self.download.assert_not_called()
        self.api.return_value = {'download_urls': {'mp3': self.url}}
        self.remote.status_code = 302
        self.assertEqual(self.url_open(self.voicemail).status_code, 502)
        self.remote.iter_content.assert_not_called()
        self.remote.status_code = 200
        self.remote.iter_content.return_value = []
        self.assertEqual(self.url_open(self.voicemail).status_code, 404)
        self.remote.iter_content.return_value = [b'123', b'45']
        with patch.object(mailbox, 'MAX_AUDIO', 4):
            self.assertEqual(self.url_open(self.voicemail).status_code, 413)
        self.remote.iter_content.side_effect = requests.Timeout()
        self.assertEqual(self.url_open(self.voicemail).status_code, 502)


@tagged('post_install', '-at_install')
class TestTelnyxDeviceHttp(TelnyxTestCommon, HttpCase):
    def setUp(self):
        super().setUp()
        employee = self._create_web_phone_user('tnx_invitee')
        settings = type(self.env['connect.settings'])
        self.startPatcher(patch.object(settings, '_telnyx_identity', return_value='account'))
        client = self.startPatcher(patch.object(settings, '_get_telnyx_client'))
        self.create = client.return_value.with_options.return_value.telephony_credentials.create
        self.device = self.env['connect.telnyx.device'].create({'name': 'Mobile', 'employee_id': employee.id})
        self.device.action_invite()
        self.path = urlsplit(self.device._provision_url()).path

    def _assert_refused(self, response, status=404):
        self.assertEqual(response.status_code, status)
        self.assertFalse(response.content)
        self.assertIn('no-store', response.headers['Cache-Control'])

    def test_only_one_secure_get_can_redeem_an_invitation(self):
        self.create.return_value.data = MagicMock(id='issued', sip_username='device', sip_password='a<&b')
        self._assert_refused(self.url_open(self.path))
        # HttpCase serves plain HTTP. Simulate TLS termination at the proxy.
        with patch.object(Request, 'is_secure', True):
            self._assert_refused(self.url_open(self.path.replace(self.device._signature(), 'invalid')))
            self.create.assert_not_called()
            result = self.url_open(self.path)
            self.assertEqual(result.status_code, 200)
            self.assertIn('application/xml', result.headers['Content-Type'])
            self.assertIn('no-store', result.headers['Cache-Control'])
            self.assertEqual(result.headers['Referrer-Policy'], 'no-referrer')
            entries = ElementTree.fromstring(result.content).iterfind('.//{*}entry')
            self.assertEqual({e.attrib['name']: e.text for e in entries}['passwd'], 'a<&b')
            self._assert_refused(self.url_open(self.path))
        self.create.assert_called_once()

    def test_lost_carrier_response_consumes_invitation_without_a_second_request(self):
        self.create.side_effect = TimeoutError()
        with patch.object(Request, 'is_secure', True):
            self._assert_refused(self.url_open(self.path), 503)
            self._assert_refused(self.url_open(self.path))
        self.create.assert_called_once()
        compat.invalidate_recordset(self.device)
        self.assertEqual(self.device.state, 'review')
