# -*- coding: utf-8 -*-
"""Recording upload webhook tests."""
from odoo.addons.connect import compat
import time
from unittest.mock import patch

from odoo.exceptions import ValidationError
from odoo.sql_db import db_connect
from odoo.tests import tagged, HttpCase, new_test_user
from odoo.tools import mute_logger
from odoo.addons.connect.compat import binary_content

from .common import AGENT_TOKEN

WAV = b'RIFF\x00\x00\x00\x00WAVEfmt fake-audio-payload'


@tagged('post_install', '-at_install', 'connect_asterisk')
class TestRecordingWebhook(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['connect.settings'].set_param('asterisk_enabled', True)
        cls.env['connect.settings'].set_param(
            'asterisk_agent_token', AGENT_TOKEN)
        cls.Channel = cls.env['connect.channel']
        cls.Recording = cls.env['connect.recording']

    def _put(self, filename, data=WAV, token=AGENT_TOKEN):
        headers = {'Content-Type': 'application/octet-stream'}
        if token:
            headers['Authorization'] = 'Bearer %s' % token
        return self.opener.put(
            self.base_url() + '/asterisk/webhook/recording/%s' % filename,
            data=data, headers=headers, timeout=30)

    def _new_channel(self, sid):
        self.Channel._on_ami_new_channel({
            'Event': 'Newchannel', 'Uniqueid': sid, 'Linkedid': sid,
            'Channel': 'PJSIP/trunk-9000', 'CallerIDNum': '+15550002222',
            'Exten': '101', 'ChannelStateDesc': 'Ring',
            'EventTime': time.time(),
        })
        return self.Channel.search([('sid', '=', sid)])

    def test_archive_playback_checks_access_expiration_and_ranges(self):
        actor = new_test_user(self.env, login='ast-audio', password='ast-audio', groups='connect.group_user')
        outsider = new_test_user(self.env, login='ast-out', password='ast-out', groups='connect.group_user')
        audio = self.Recording.create({'call_sid': 'private-audio', 'source': 'asterisk',
                                       'asterisk_scope': 'answerer', 'called_user': actor.id})
        archive = self.env['connect.asterisk.archive'].create({
            'recording_id': audio.id, 'key': 'example.wav', 'state': 'ready', 'size': len(WAV)})
        path = '/connect/asterisk/recording/%d' % audio.id
        self.assertEqual(audio._get_media_src(True), path)

        def download(record, output):
            self.assertEqual(record.id, archive.id)
            output.write(WAV)

        self.authenticate(outsider.login, 'ast-out')
        with patch.object(type(archive), '_download', autospec=True, side_effect=download) as fetch:
            self.assertEqual(self.url_open(path).status_code, 404)
            fetch.assert_not_called()
            self.authenticate(actor.login, 'ast-audio')
            response = self.url_open(path)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, WAV)
            self.assertIn('no-store', response.headers['Cache-Control'])
            self.assertEqual(response.headers['X-Content-Type-Options'], 'nosniff')
            part = self.url_open(path, headers={'Range': 'bytes=0-3'})
            self.assertEqual(part.status_code, 206)
            self.assertEqual(part.content, b'RIFF')
            self.assertEqual(part.headers['Content-Range'], 'bytes 0-3/%s' % len(WAV))
            fetch.side_effect = ValidationError('storage offline')
            self.assertEqual(self.url_open(path).status_code, 503)
            fetch.reset_mock()
            archive.state = 'expired'
            self.assertEqual(self.url_open(path).status_code, 404)
            fetch.assert_not_called()

    def test_automatic_audio_removal_cannot_be_undone_by_an_upload_retry(self):
        audio = self.Recording.create({'source': 'asterisk', 'call_sid': 'removed',
                                       'asterisk_audio_removed': True, 'transcript': 'Private text'})
        self.assertEqual(self._put('removed.wav').status_code, 200)
        compat.invalidate_recordset(audio)
        self.assertFalse(audio.recording_attachment)
        self.assertEqual(audio.transcript, 'Private text')

    def test_requires_token(self):
        self.assertEqual(self._put('uid-x.wav', token=None).status_code, 401)
        self.assertEqual(
            self._put('uid-x.wav', token='wrong').status_code, 401)

    def test_recording_after_channel_links_immediately(self):
        channel = self._new_channel('uid-rec-1')
        response = self._put('uid-rec-1.wav')
        self.assertEqual(response.status_code, 200)
        recording = self.Recording.search([('call_sid', '=', 'uid-rec-1')])
        self.assertTrue(recording)
        self.assertEqual(recording.channel, channel)
        self.assertEqual(recording.call, channel.call)
        self.assertEqual(recording.source, 'asterisk')
        self.assertTrue(recording.recording_attachment)

    def test_recording_before_channel_linked_on_hangup(self):
        response = self._put('uid-rec-2.wav')
        self.assertEqual(response.status_code, 200)
        recording = self.Recording.search([('call_sid', '=', 'uid-rec-2')])
        self.assertTrue(recording)
        self.assertFalse(recording.channel)
        channel = self._new_channel('uid-rec-2')
        self.Channel._on_ami_hangup({
            'Event': 'Hangup', 'Uniqueid': 'uid-rec-2',
            'Linkedid': 'uid-rec-2', 'Channel': 'PJSIP/trunk-9000',
            'CallerIDNum': '+15550002222', 'Exten': '101',
            'ChannelStateDesc': 'Up', 'Cause': '16',
            'EventTime': time.time(),
        })
        self.assertEqual(recording.channel, channel)
        self.assertEqual(recording.call, channel.call)

    def test_recording_before_hangup_receives_final_duration(self):
        channel = self._new_channel('uid-early')
        start = time.time()
        event = {'Uniqueid': 'uid-early', 'Linkedid': 'uid-early',
                 'Channel': 'PJSIP/trunk-9000', 'ChannelStateDesc': 'Up'}
        self.Channel._on_ami_new_state(dict(event, EventTime=start))
        self.assertEqual(self._put('uid-early.wav').status_code, 200)
        recording = self.Recording.search([('call_sid', '=', 'uid-early')])
        self.assertFalse(recording.duration)
        self.Channel._on_ami_hangup(dict(event, Cause='16', EventTime=start + 12))
        self.assertEqual(recording.channel, channel)
        self.assertEqual(recording.duration, channel.duration)
        self.assertTrue(recording.duration)

    def test_failed_archive_registration_rolls_back_the_recording(self):
        archive = type(self.env['connect.asterisk.archive'])
        with patch.object(archive, '_enqueue', autospec=True, side_effect=ValueError('storage')), \
                mute_logger('odoo.addons.connect_asterisk.controllers.webhooks'):
            self.assertEqual(self._put('uid-partial.wav').status_code, 500)
        self.assertFalse(self.Recording.search([('call_sid', '=', 'uid-partial')]))
        with patch.object(archive, '_enqueue', autospec=True) as enqueue:
            self.assertEqual(self._put('uid-partial.wav').status_code, 200)
            enqueue.assert_called_once()

    def test_duplicate_upload_skipped(self):
        self._new_channel('uid-rec-3')
        self.assertEqual(self._put('uid-rec-3.wav').status_code, 200)
        self.assertEqual(self._put('uid-rec-3.wav').status_code, 200)
        self.assertEqual(self.Recording.search_count(
            [('call_sid', '=', 'uid-rec-3')]), 1)

    def test_overlapping_upload_is_retried_later(self):
        with db_connect(self.env.cr.dbname).cursor() as other:
            other.execute('SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))',
                          ('connect_asterisk.recording', 'uid-overlap'))
            self.assertEqual(self._put('uid-overlap.wav').status_code, 503)
        self.assertFalse(self.Recording.search([('call_sid', '=', 'uid-overlap')]))
        self.assertEqual(self._put('uid-overlap.wav').status_code, 200)
        self.assertEqual(self.Recording.search_count([('call_sid', '=', 'uid-overlap')]), 1)

    def test_empty_body_rejected(self):
        self.assertEqual(self._put('uid-rec-4.wav', data=b'').status_code,
                         400)

    def test_disabled_recordings_rejected(self):
        self.env['connect.settings'].set_param('asterisk_recordings_enabled', False)
        self.assertEqual(self._put('uid-disabled.wav').status_code, 403)
        self.assertFalse(self.Recording.search([('call_sid', '=', 'uid-disabled')]))

    def test_reupload_fills_missing_audio_only(self):
        channel = self._new_channel('uid-refetch')
        recording = self.Recording.create({
            'source': 'asterisk', 'call_sid': channel.sid,
            'call': channel.call.id, 'channel': channel.id})
        self.assertEqual(self._put('uid-refetch.wav').status_code, 200)
        self.assertEqual(self._put('uid-refetch.wav', b'duplicate').status_code, 200)
        compat.invalidate_recordset(recording)
        self.assertEqual(binary_content(recording.recording_attachment), WAV)
        self.assertEqual(self.Recording.search([('call_sid', '=', channel.sid)]), recording)
