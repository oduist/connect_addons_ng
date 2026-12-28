# -*- coding: utf-8 -*-
import base64
from unittest.mock import MagicMock, patch

import requests

from odoo.tests import tagged

from odoo.addons.connect_8x8.models.recording import Recording
from odoo.addons.connect_8x8.models.settings import Settings

from .common import EightX8TestCommon


@tagged('post_install', '-at_install')
class TestEightX8Recording(EightX8TestCommon):

    def _recorded_call(self):
        channel = self.env['connect.channel'].sudo().process_channel_event({
            'sid': 'call-rec', 'caller': '+15550009999',
            'called': '+15550001234', 'technical_direction': 'inbound',
            'status': 'completed', 'duration': 40})
        channel.write({'eightx8_session_id': 'session-rec'})
        self.env['connect.call'].sudo().process_call_event(channel)
        channel.call.write({
            'eightx8_session_id': 'session-rec',
            'eightx8_session_status': 'COMPLETED',
            'eightx8_recording_pending': True})
        return channel.call

    def _fetch(self, call, recordings, audio=b'audio-bytes'):
        def api(_self, method, path, **kw):
            self.assertEqual(path, 'recordings/session-rec')
            return {'recordings': recordings, 'statusCode': 0}

        with patch.object(Settings, '_eightx8_voice_request', autospec=True,
                          side_effect=api), patch.object(
                Recording, '_eightx8_download', autospec=True,
                return_value=audio):
            self.env['connect.recording'].sudo(
            ).eightx8_fetch_pending_recordings()

    def test_cron_stores_the_uploaded_recording(self):
        call = self._recorded_call()
        self._fetch(call, [{
            'recordingId': 'rec-1', 'sessionId': 'session-rec',
            'status': 'CALLBACK_COMPLETED', 'duration': 38,
            'externalFileUrl': 'https://bucket.example.test/rec-1.mp3'}])
        recording = self.env['connect.recording'].sudo().search(
            [('sid', '=', 'rec-1')])
        self.assertEqual(len(recording), 1)
        self.assertEqual(recording.call, call)
        self.assertEqual(recording.duration, 38)
        self.assertEqual(recording.source, '8x8')
        self.assertEqual(
            base64.b64decode(recording.recording_attachment), b'audio-bytes')
        self.assertEqual(recording.recording_filename, 'rec-1.mp3')
        self.assertFalse(call.eightx8_recording_pending)

    def test_unreachable_file_keeps_the_url(self):
        call = self._recorded_call()
        self._fetch(call, [{
            'recordingId': 'rec-2', 'status': 'UPLOAD_COMPLETED',
            'externalFileUrl': 'sftp://private.example.test/rec-2.mp3'}],
            audio=None)
        recording = self.env['connect.recording'].sudo().search(
            [('sid', '=', 'rec-2')])
        self.assertFalse(recording.recording_attachment)
        self.assertEqual(recording.media_url,
                         'sftp://private.example.test/rec-2.mp3')

    def test_processing_recording_is_retried(self):
        call = self._recorded_call()
        self._fetch(call, [{'recordingId': 'rec-3', 'status': 'PROCESSING'}])
        self.assertTrue(call.eightx8_recording_pending)
        self.assertEqual(call.eightx8_recording_attempts, 1)
        self.assertFalse(self.env['connect.recording'].sudo().search(
            [('sid', '=', 'rec-3')]))

    def test_vru_webhook_fetches_immediately(self):
        call = self._recorded_call()
        call.write({'eightx8_recording_pending': False})

        def api(_self, method, path, **kw):
            return {'recordings': [{
                'recordingId': 'rec-4', 'status': 'UPLOAD_COMPLETED',
                'externalFileUrl': 'https://bucket.example.test/rec-4.mp3'}]}

        with patch.object(Settings, '_eightx8_voice_request', autospec=True,
                          side_effect=api), patch.object(
                Recording, '_eightx8_download', autospec=True,
                return_value=b'x'):
            self._as_webhook('connect.recording')._on_eightx8_recording_status({
                'sessionId': 'session-rec', 'recordingId': 'rec-4',
                'durationSeconds': 25, 'status': 'UPLOAD_COMPLETED'})
        self.assertTrue(self.env['connect.recording'].sudo().search(
            [('sid', '=', 'rec-4')]))
        self.assertFalse(call.eightx8_recording_pending)

    def test_recording_listed_later_is_retried(self):
        call = self._recorded_call()
        self._fetch(call, [])
        self.assertTrue(call.eightx8_recording_pending)

    def test_answering_employee_can_open_the_recording(self):
        employee = self._create_phone_user('eightx8_recorded')
        self._grant_group(employee.user, 'connect.group_user')
        call = self._recorded_call()
        call.answered_user = employee.user
        self._fetch(call, [{
            'recordingId': 'rec-5', 'status': 'UPLOAD_COMPLETED',
            'externalFileUrl': 'https://bucket.example.test/rec-5.mp3'}])
        recording = self.env['connect.recording'].with_user(employee.user).search(
            [('sid', '=', 'rec-5')])
        self.assertEqual(len(recording), 1)

    def test_failed_callback_still_has_a_recording(self):
        call = self._recorded_call()
        self._fetch(call, [{
            'recordingId': 'rec-6', 'status': 'CALLBACK_FAILED',
            'externalFileUrl': 'https://bucket.example.test/rec-6.mp3'}])
        self.assertTrue(self.env['connect.recording'].sudo().search(
            [('sid', '=', 'rec-6')]))
        self.assertFalse(call.eightx8_recording_pending)

    def test_interrupted_download_returns_no_audio(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.iter_content.side_effect = requests.ConnectionError('lost')
        with patch('odoo.addons.connect_8x8.models.recording.requests.get',
                   return_value=response):
            self.assertIs(self.env['connect.recording']._eightx8_download(
                'https://bucket.example.test/rec.mp3'), False)

    def test_interrupted_download_is_retried(self):
        call = self._recorded_call()
        item = {
            'recordingId': 'rec-7', 'status': 'UPLOAD_COMPLETED',
            'externalFileUrl': 'https://bucket.example.test/rec-7.mp3'}
        Recording_ = self.env['connect.recording'].sudo()
        self._fetch(call, [item], audio=False)
        self.assertTrue(call.eightx8_recording_pending)
        self.assertFalse(Recording_.search([('sid', '=', 'rec-7')]))
        self._fetch(call, [item])
        self.assertTrue(Recording_.search([('sid', '=', 'rec-7')]).recording_attachment)
        self.assertFalse(call.eightx8_recording_pending)

    def test_last_attempt_keeps_the_link(self):
        call = self._recorded_call()
        call.eightx8_recording_attempts = 10
        self._fetch(call, [{
            'recordingId': 'rec-8', 'status': 'UPLOAD_COMPLETED',
            'externalFileUrl': 'https://bucket.example.test/rec-8.mp3'}], audio=False)
        self.assertTrue(self.env['connect.recording'].sudo().search(
            [('sid', '=', 'rec-8')]).media_url)
        self.assertFalse(call.eightx8_recording_pending)

    def test_upload_webhook_restarts_the_attempts(self):
        call = self._recorded_call()
        call.write({
            'eightx8_recording_pending': False, 'eightx8_recording_attempts': 10})
        with patch.object(Settings, '_eightx8_voice_request', autospec=True,
                          return_value={'recordings': []}):
            self._as_webhook('connect.recording')._on_eightx8_recording_status(
                {'sessionId': 'session-rec'})
        self.assertTrue(call.eightx8_recording_pending)
        self.assertEqual(call.eightx8_recording_attempts, 0)

    def test_cron_keeps_every_call_and_takes_new_ones_first(self):
        retried = self._recorded_call()
        retried.eightx8_recording_attempts = 3
        new = self.env['connect.call'].sudo().create({
            'eightx8_session_id': 'session-new', 'direction': 'incoming',
            'eightx8_session_status': 'COMPLETED', 'eightx8_recording_pending': True})
        order = []
        with patch.object(
                Recording, '_eightx8_fetch_session_recordings', autospec=True,
                side_effect=lambda _self, call: order.append(call) or (0, True)), patch(
                'odoo.addons.connect_8x8.models.recording.config',
                {'test_enable': False}), patch.object(self.env.cr, 'commit') as commit:
            self.env['connect.recording'].sudo().eightx8_fetch_pending_recordings()
        self.assertEqual(
            [call for call in order if call in retried + new], [new, retried])
        self.assertEqual(commit.call_count, len(order))
