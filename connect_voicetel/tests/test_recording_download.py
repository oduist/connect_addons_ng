# -*- coding: utf-8 -*-
"""Recordings are pulled into Odoo on the status callback (ADR-066 decision 7).

VoiceML keeps the WAV locally only until it is uploaded to the tenant's own
bucket or cleaned up, so the audio is stored on the record while the
callback runs; a failed download keeps the media URL for the proxy.
"""
from unittest.mock import patch

import requests

from odoo.exceptions import AccessError
from odoo.tests import tagged, new_test_user

from .common import VoiceTelTestCommon

RECORDING_URL = 'https://voiceml.voicetel.com/2010-04-01/Accounts/AC1/Recordings/REdownload1'


class _Response:
    def __init__(self, content=b'RIFF....WAVEfmt ', status=200,
                 content_type='audio/x-wav'):
        self.content = content
        self.status_code = status
        self.headers = {'Content-Type': content_type}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


@tagged('at_install', '-post_install')
class TestRecordingDownload(VoiceTelTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        settings = cls.env['connect.settings'].sudo()
        settings.set_param('voicetel_account_sid', 'AC1')
        settings.set_param('voicetel_api_key', 'key')
        settings.set_param('transcript_calls', False)
        cls.channel = cls.env['connect.channel'].sudo().create({
            'sid': 'CAdownload1',
            'caller': '+15550001111',
            'called': '+15550002222',
        })

    def _params(self, sid='REdownload1', status='completed'):
        return {
            'AccountSid': 'AC1',
            'CallSid': 'CAdownload1',
            'RecordingSid': sid,
            'RecordingUrl': RECORDING_URL,
            'RecordingStatus': status,
            'RecordingDuration': '12',
            'RecordingSource': 'DialVerb',
        }

    def test_completed_recording_is_stored_as_an_attachment(self):
        with patch.object(requests, 'get', return_value=_Response()) as get:
            self.env['connect.recording'].on_voicetel_recording_status(
                self._params())

        recording = self.env['connect.recording'].sudo().search(
            [('sid', '=', 'REdownload1')], limit=1)
        self.assertTrue(recording)
        self.assertTrue(recording.recording_attachment)
        self.assertEqual(recording.recording_filename, 'REdownload1.wav')
        self.assertEqual(recording.media_url, RECORDING_URL)
        self.assertEqual(recording.duration, 12)
        self.assertEqual(recording.channel, self.channel)
        # Fetched with the account credentials, not anonymously.
        self.assertEqual(get.call_args.kwargs.get('auth'), ('AC1', 'key'))

    def test_a_failed_download_keeps_the_media_url(self):
        with patch.object(requests, 'get', return_value=_Response(status=410)):
            self.env['connect.recording'].on_voicetel_recording_status(
                self._params(sid='REdownload2'))

        recording = self.env['connect.recording'].sudo().search(
            [('sid', '=', 'REdownload2')], limit=1)
        self.assertTrue(recording)
        self.assertFalse(recording.recording_attachment)
        self.assertEqual(recording.media_url, RECORDING_URL)

    def test_a_second_callback_for_the_same_sid_does_not_duplicate(self):
        with patch.object(requests, 'get', return_value=_Response()):
            self.env['connect.recording'].on_voicetel_recording_status(
                self._params(sid='REdownload3'))
            self.env['connect.recording'].on_voicetel_recording_status(
                self._params(sid='REdownload3'))

        self.assertEqual(
            self.env['connect.recording'].sudo().search_count(
                [('sid', '=', 'REdownload3')]), 1)

    def test_in_progress_callbacks_store_nothing(self):
        with patch.object(requests, 'get') as get:
            self.env['connect.recording'].on_voicetel_recording_status(
                self._params(sid='REdownload4', status='in-progress'))

        get.assert_not_called()
        self.assertFalse(self.env['connect.recording'].sudo().search(
            [('sid', '=', 'REdownload4')]))

    def test_a_url_off_the_voiceml_host_is_never_fetched(self):
        """A forged callback must not turn the server into an HTTP client."""
        params = self._params(sid='REdownload5')
        params['RecordingUrl'] = 'http://169.254.169.254/latest/meta-data/'
        with patch.object(requests, 'get') as get:
            self.env['connect.recording'].on_voicetel_recording_status(params)

        get.assert_not_called()
        recording = self.env['connect.recording'].sudo().search(
            [('sid', '=', 'REdownload5')], limit=1)
        self.assertTrue(recording)
        self.assertFalse(recording.recording_attachment)

    def test_a_logged_in_user_cannot_report_a_recording(self):
        """The adapter is a public model method: RPC reaches it directly."""
        user = new_test_user(
            self.env, login='vtrecuser',
            groups='base.group_user,connect.group_user')
        with patch.object(requests, 'get') as get, \
                self.assertRaises(AccessError):
            self.env['connect.recording'].with_user(
                user).on_voicetel_recording_status(
                    self._params(sid='REdownload6'))

        get.assert_not_called()
        self.assertFalse(self.env['connect.recording'].sudo().search(
            [('sid', '=', 'REdownload6')]))

    def test_the_webhook_user_reports_a_recording(self):
        webhook_user = self.env.ref('connect.user_connect_webhook')
        with patch.object(requests, 'get', return_value=_Response()):
            self.env['connect.recording'].with_user(
                webhook_user).on_voicetel_recording_status(
                    self._params(sid='REdownload7'))

        recording = self.env['connect.recording'].sudo().search(
            [('sid', '=', 'REdownload7')], limit=1)
        self.assertTrue(recording.recording_attachment)
