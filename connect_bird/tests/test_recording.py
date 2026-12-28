# -*- coding: utf-8 -*-
import base64
import logging
from unittest.mock import patch

from odoo.tests import tagged
from odoo.tools import mute_logger

from odoo.addons.connect_bird.models.call import BIRD_RECORDING_MAX_ATTEMPTS

from .common import BirdTestCommon, BirdApiMock, FakeResponse, \
    patch_bird_request


def listing(*items):
    """Bird inventory from (recording id, stream state) pairs."""
    return {
        'media': [{'id': 'm-' + rec, 'state': state, 'audio_ms': 42000}
                  for rec, state in items],
        'recordings': [{'id': rec, 'leg_id': 'leg-1', 'media_id': 'm-' + rec}
                       for rec, state in items],
    }


@tagged('at_install', '-post_install')
class TestBirdRecording(BirdTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.call = cls.env['connect.call'].sudo().create({
            'caller': '+15550200',
            'called': '+31612345678',
            'status': 'completed',
            'direction': 'outgoing',
            'bird_call_id': 'call-rec-1',
            'bird_recording_pending': True,
        })

    def _patch_download(self, content=b'AUDIO'):
        def get(url, headers=None, **kwargs):
            if url.endswith('/audio'):
                self.assertEqual(headers['Authorization'], 'Bearer bk_eu1_testkey')
                return FakeResponse(302, headers={
                    'location': 'https://s3.example.com/fresh?sig=new'})
            # The storage host must not get the access key.
            self.assertFalse(headers)
            return FakeResponse(200, content=content,
                                headers={'content-type': 'audio/mpeg'})

        return patch(
            'odoo.addons.connect_bird.models.recording.httpx.get', side_effect=get)

    def test_cron_fetches_and_stores_recording(self):
        mock = BirdApiMock({
            ('GET', '/voice/calls/call-rec-1/recordings'):
                listing(('rec-1', 'available')),
        })
        with patch_bird_request(mock), self._patch_download(b'AUDIO'):
            self.env['connect.recording']._cron_fetch_bird_recordings()
        recording = self.env['connect.recording'].search(
            [('sid', '=', 'rec-1')])
        self.assertEqual(len(recording), 1)
        self.assertEqual(recording.call, self.call)
        self.assertEqual(recording.source, 'bird')
        self.assertEqual(recording.duration, 42)
        self.assertEqual(recording.recording_filename, 'rec-1.mp3')
        self.assertEqual(
            base64.b64decode(recording.recording_attachment), b'AUDIO')
        self.assertFalse(self.call.bird_recording_pending)

    def test_cron_retries_until_max_attempts(self):
        mock = BirdApiMock(
            {('GET', '/voice/calls/call-rec-1/recordings'): {'recordings': []}})
        with patch_bird_request(mock):
            self.env['connect.recording']._cron_fetch_bird_recordings()
            self.assertTrue(self.call.bird_recording_pending)
            self.assertEqual(self.call.bird_recording_attempts, 1)
            self.call.bird_recording_attempts = BIRD_RECORDING_MAX_ATTEMPTS
            self.env['connect.recording']._cron_fetch_bird_recordings()
        self.assertFalse(self.call.bird_recording_pending)

    def test_get_transcript_refreshes_presigned_url(self):
        recording = self.env['connect.recording'].sudo().create({
            'sid': 'rec-2',
            'call_sid': 'leg-1',
            'call': self.call.id,
            'source': 'bird',
            'media_url': 'https://s3.example.com/expired',
        })
        # No OpenAI key configured: core get_transcript exits with False
        # after the Bird override has refreshed the pre-signed URL.
        with self._patch_download():
            result = recording.get_transcript(fail_silently=True)
        self.assertIs(result, False)
        self.assertEqual(recording.media_url,
                         'https://s3.example.com/fresh?sig=new')

    def test_partial_recordings_retry_and_agent_access(self):
        agent = self._create_connect_user('bird_recording_agent')
        self.call.write({'direction': 'incoming', 'answered_user': agent.user.id})
        pages = [
            listing(('rec-first', 'available'), ('rec-later', 'open')),
            listing(('rec-first', 'available'), ('rec-later', 'available')),
        ]
        mock = BirdApiMock(default=lambda payload, params: pages.pop(0))
        with patch_bird_request(mock), self._patch_download() as download:
            self.env['connect.recording']._cron_fetch_bird_recordings()
            self.assertTrue(self.call.bird_recording_pending)
            self.env['connect.recording']._cron_fetch_bird_recordings()
        # Two requests for each recording, the first is not repeated.
        self.assertEqual(download.call_count, 4)
        self.assertFalse(self.call.bird_recording_pending)
        records = self.env['connect.recording'].with_user(agent.user).search([
            ('call', '=', self.call.id)])
        self.assertEqual(set(records.mapped('sid')), {'rec-first', 'rec-later'})

    def test_failed_recording_does_not_stop_other_calls(self):
        other = self.call.copy({
            'bird_call_id': 'call-rec-2', 'bird_recording_pending': True})

        def broken(payload, params):
            self.env.cr.execute('SELECT 1 / 0')

        mock = BirdApiMock({
            ('GET', '/voice/calls/call-rec-1/recordings'): broken,
            ('GET', '/voice/calls/call-rec-2/recordings'):
                listing(('rec-other', 'available')),
        })
        with patch_bird_request(mock), self._patch_download(), \
                mute_logger('odoo.sql_db', 'odoo.addons.connect_bird.models.recording'):
            self.env['connect.recording']._cron_fetch_bird_recordings()
        self.assertEqual(self.call.bird_recording_attempts, 1)
        self.assertTrue(self.call.bird_recording_pending)
        self.assertFalse(other.bird_recording_pending)

    def test_empty_download_is_retried(self):
        mock = BirdApiMock(default=listing(('rec-empty', 'available')))
        with patch_bird_request(mock), self._patch_download(b''):
            self.env['connect.recording']._cron_fetch_bird_recordings()
        self.assertTrue(self.call.bird_recording_pending)
        self.assertFalse(self.env['connect.recording'].search(
            [('sid', '=', 'rec-empty')]))

    def test_shared_and_failed_streams(self):
        data = listing(('rec-a', 'available'), ('rec-failed', 'failed'))
        # The same stream heard on another leg.
        data['recordings'].append(
            {'id': 'rec-b', 'leg_id': 'leg-2', 'media_id': 'm-rec-a'})
        with patch_bird_request(BirdApiMock(default=data)), self._patch_download():
            self.env['connect.recording']._cron_fetch_bird_recordings()
        self.assertEqual(self.env['connect.recording'].search(
            [('call', '=', self.call.id)]).mapped('sid'), ['rec-a'])
        self.assertFalse(self.call.bird_recording_pending)

    def test_signed_url_is_not_logged(self):
        self.assertFalse(logging.getLogger('httpx').isEnabledFor(logging.INFO))

    def test_cron_commits_after_each_call(self):
        mock = BirdApiMock(default=listing(('rec-commit', 'available')))
        with patch_bird_request(mock), self._patch_download(), patch(
                'odoo.addons.connect_bird.models.recording.config',
                {'test_enable': False}), patch.object(self.env.cr, 'commit') as commit:
            self.env['connect.recording']._cron_fetch_bird_recordings()
        self.assertEqual(commit.call_count, len(mock.calls))
        self.assertTrue(commit.called)
