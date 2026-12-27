from odoo.addons.connect import compat
from types import SimpleNamespace
from unittest.mock import patch

from odoo.exceptions import ValidationError
from odoo.tests import HttpCase, tagged

from odoo.addons.connect_telnyx.models.utils import (
    REDACTED,
    redact_telnyx_debug_payload,
)

from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxRecording(TelnyxTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('debug_mode', True)
        cls.call = cls.env['connect.call'].create({
            'caller': '+15550001111',
            'called': '+15550002222',
            'direction': 'incoming',
            'status': 'completed',
        })
        cls.channel = cls.env['connect.channel'].create({
            'call': cls.call.id,
            'sid': 'v3:webhook-call-sid',
            'caller': cls.call.caller,
            'called': cls.call.called,
            'technical_direction': 'inbound',
            'status': 'completed',
            'call_type': 'phone',
        })

    def test_recording_import_prefers_control_id_and_falls_back_to_leg_and_wav(self):
        resource = SimpleNamespace(
            id='carrier-recording', call_control_id=self.channel.sid, call_leg_id='other-leg',
            duration_millis=12999, source='Dial', status='completed',
            download_urls=SimpleNamespace(mp3='https://example.test/a.mp3', wav='https://example.test/a.wav'))
        prepare = self.env['connect.recording']._telnyx_prepare_data
        values = prepare(resource)
        self.assertEqual(values['telnyx_recording_id'], resource.id)
        self.assertEqual(values['media_url'], resource.download_urls.mp3)
        self.assertEqual(values['duration'], 12)
        self.assertEqual(values['call'], self.call.id)
        self.assertEqual(values['channel'], self.channel.id)
        resource.call_control_id = None
        resource.call_leg_id = self.channel.sid
        resource.download_urls.mp3 = None
        fallback = prepare(resource)
        self.assertEqual(fallback['call_sid'], self.channel.sid)
        self.assertEqual(fallback['media_url'], resource.download_urls.wav)
        unknown = prepare(SimpleNamespace(id='unlinked', call_leg_id='unknown-leg'))
        self.assertFalse({'call', 'call_sid', 'channel'}.intersection(unknown))
        self.assertFalse(unknown['media_url'])

    def test_unlinked_recording_keeps_core_permissions(self):
        user = self._create_connect_user('telnyx_recording_reader').user
        self._grant_group(user, 'connect.group_user')
        recording = self.env['connect.recording'].with_context(
            skip_transcription=True).create({'sid': 'unlinked-recording'})
        domain = [('id', '=', recording.id)]
        admin = self.env.ref('base.user_admin')
        self.assertTrue(compat.has_access(recording.with_user(admin), 'read'))
        self.assertEqual(recording.with_user(admin).search(domain), recording)
        self.assertFalse(compat.has_access(recording.with_user(user), 'read'))
        self.assertFalse(recording.with_user(user).search(domain))

    def test_debug_payload_redacts_recording_url_without_mutation(self):
        payload = {
            'CallSid': 'v3:test',
            'nested': {'recording_url': 'https://example.test/signed'},
        }

        safe_payload = redact_telnyx_debug_payload(payload)

        self.assertEqual(safe_payload['nested']['recording_url'], REDACTED)
        self.assertEqual(
            payload['nested']['recording_url'],
            'https://example.test/signed',
        )

    def test_inbound_first_status_conflict_retries_and_keeps_one_recording(self):
        from odoo import release
        from odoo.tools.misc import mute_logger

        if release.version_info[0] < 19:
            self.skipTest('Requires the Odoo 19 retry signal')
        from odoo.exceptions import ConcurrencyError

        event = {'CallSid': 'v3:inbound-retry', 'Direction': 'inbound', 'CallStatus': 'in-progress',
                 'From': '+12025550123', 'To': '+12025550124'}
        calls = self.env['connect.call']
        channels = self.env['connect.channel']
        call_id = calls._on_telnyx_call_status(event)
        domain = [('sid', '=', event['CallSid'])]
        leg = channels.search(domain).ensure_one()
        self.assertEqual(leg.telnyx_api_sid, event['CallSid'])
        self.assertFalse(leg._telnyx_api_origin())
        # Reproduce the second request's stale snapshot. Exercise the real
        # unique constraint and Odoo retry signal without committing test data.
        search = type(channels).search

        def stale_snapshot(model, args, *pos, **kwargs):
            return model.browse() if args == domain else search(model, args, *pos, **kwargs)

        with mute_logger('odoo.sql_db'), self.assertRaises(ConcurrencyError), patch.object(
                type(channels), 'search', autospec=True, side_effect=stale_snapshot):
            calls._on_telnyx_call_status(event)
        self.assertEqual(calls._on_telnyx_call_status(event), call_id)
        self.assertEqual(channels.search(domain), leg)
        self.assertEqual(calls.search([('telnyx_call_sid', '=', leg.sid)]).ids, [call_id])
        receipt = {'CallSid': leg.sid, 'RecordingSid': 'inbound-file', 'RecordingStatus': 'completed'}
        for _ in range(2):
            self.env['connect.recording']._on_telnyx_recording_status(receipt)
        self.assertEqual(leg.call.recording_ids.ensure_one().channel, leg)

    def test_recording_keeps_webhook_call_and_channel_links(self):
        webhook_url = (
            'https://example.test/webhook.mp3?X-Amz-Signature=webhook-secret'
        )
        params = {
            'RecordingSid': 'recording-1',
            'CallSid': self.channel.sid,
            'RecordingUrl': webhook_url,
            'RecordingDuration': '10',
            'RecordingStatus': 'completed',
        }

        with patch.object(
            type(self.settings),
            '_get_telnyx_client',
            autospec=True,
        ) as client:
            self.env['connect.recording']._on_telnyx_recording_status(params)
            self.env['connect.recording']._on_telnyx_recording_status(params)

        recording = self.env['connect.recording'].search([
            ('sid', '=', 'recording-1'),
        ])
        self.assertEqual(len(recording), 1)
        self.assertEqual(recording.call, self.call)
        self.assertEqual(recording.channel, self.channel)
        self.assertEqual(recording.call_sid, self.channel.sid)
        client.assert_not_called()
        self.assertEqual(recording.media_url, '/connect/recording/%d' % recording.id)
        self.assertEqual(recording.duration, 10)
        self.assertEqual(recording.source, 'call')
        self.assertEqual(recording.telnyx_recording_id, 'recording-1')
        self.assertEqual(self.call.recording, recording)

        debug_record = self.env['connect.debug'].search([
            ('message', 'ilike', 'On recording status'),
        ], order='id desc', limit=1)
        self.assertTrue(debug_record)
        self.assertIn('"RecordingUrl": "{}"'.format(REDACTED),
                      debug_record.message)
        self.assertNotIn('X-Amz-Signature', debug_record.message)

    def test_click_to_call_recording_or_dial_before_parent_status(self):
        agent = self._create_web_phone_user('early_recording')
        self.settings.set_param('telnyx_fetch_call_prices', False)
        calls = self.env['connect.call']
        recordings = self.env['connect.recording']
        for first in ('recording', 'child'):
            with self.subTest(first=first):
                root = self.env['connect.channel'].create({
                    'sid': 'v3:early-' + first, 'technical_direction': 'outbound-api',
                    'caller_user': agent.user.id, 'caller_pbx_user': agent.id,
                    'telnyx_capture_policy': 'mandatory', 'telnyx_origin_company_id': self.env.company.id,
                    'caller': self.call.caller, 'called': self.call.called,
                })
                receipt = {'CallSid': root.sid, 'RecordingSid': 'rec-' + first,
                           'RecordingStatus': 'completed', 'RecordingDuration': '12'}
                child = {'CallSid': root.sid + '-dial', 'ParentCallSid': root.sid,
                         'CallStatus': 'completed', 'Direction': 'outbound-dial',
                         'From': root.caller, 'To': root.called, 'CallDuration': '10'}
                with patch.object(type(calls), 'register_call') as register, \
                        patch.object(type(recordings), '_queue_telnyx_archive') as archive:
                    recordings._on_telnyx_recording_status(dict(receipt, RecordingStatus='in-progress'))
                    self.assertFalse(root.call)
                    if first == 'child':
                        calls._on_telnyx_call_status(child)
                        self.assertEqual(root.call.status, 'completed')
                    recordings._on_telnyx_recording_status(receipt)
                    call = root.call
                    self.assertTrue(call)
                    self.assertEqual(call.caller_user, agent.user)
                    self.assertEqual(call.routing_company_id, self.env.company)
                    self.assertEqual(call.telnyx_call_sid, root.sid)
                    self.assertFalse(root.status)
                    self.assertFalse(call.duration)
                    if first == 'recording':
                        self.assertFalse(call.status)
                        calls._on_telnyx_call_status(child)
                    recordings._on_telnyx_recording_status(receipt)
                    register.assert_not_called()
                    parent = {'CallSid': root.sid, 'CallStatus': 'completed', 'CallDuration': '14'}
                    self.assertEqual(calls._on_telnyx_call_status(parent), call.id)
                    self.assertEqual(calls._on_telnyx_call_status(child), call.id)
                    recordings._on_telnyx_recording_status(receipt)
                    register.assert_called_once()
                    archive.assert_called_once()
                self.assertEqual(len(call.channels), 2)
                self.assertEqual(call.duration, 14)
                self.assertEqual(len(call.recording_ids), 1)
                self.assertEqual(call.recording_ids.channel, root)
                self.assertEqual(call.recording_ids.duration, 12)

    def test_completed_retry_fills_missing_duration_without_restarting_capture(self):
        recordings = self.env['connect.recording']
        event = {'CallSid': self.channel.sid, 'RecordingSid': 'retry-duration', 'RecordingStatus': 'completed'}
        recordings._on_telnyx_recording_status(event)
        rec = recordings.search([('telnyx_callback_key', '=', event['RecordingSid'])])
        self.assertEqual(rec.duration, 0)
        with patch.object(type(self.channel), '_telnyx_recording_event') as capture:
            for seconds in ('17', '0', '8'):
                recordings._on_telnyx_recording_status(dict(event, RecordingDuration=seconds))
                self.assertEqual(rec.duration, 17)
            capture.assert_not_called()

    def test_voicemail_retries_preserve_duration_only_for_same_recording(self):
        event = {'CallSid': self.channel.sid, 'RecordingSid': 'vm-first', 'RecordingStatus': 'completed'}
        deliver = self.call._on_telnyx_vm_recording_status
        deliver(dict(event, RecordingDuration='17'))
        for retry in (event, dict(event, RecordingDuration='0')):
            deliver(retry)
            self.assertEqual(self.call.voicemail_duration, 17)
        deliver(dict(event, RecordingSid='vm-second'))
        self.assertEqual(self.call.voicemail_duration, 0)
        deliver(dict(event, RecordingSid='vm-second', RecordingDuration='9'))
        self.assertEqual(self.call.voicemail_duration, 9)

    def test_call_status_debug_redacts_recording_url(self):
        signed_url = (
            'https://example.test/call.mp3?X-Amz-Signature=call-secret'
        )
        params = {
            'CallSid': 'v3:status-call',
            'From': '+15550001111',
            'To': '+15550002222',
            'CallStatus': 'completed',
            'RecordingUrl': signed_url,
        }
        channel_model = self.env['connect.channel']

        with patch.object(
            type(channel_model),
            'process_channel_event',
            autospec=True,
            return_value=self.channel,
        ):
            channel_model._on_telnyx_call_status(params)

        debug_record = self.env['connect.debug'].search([
            ('message', 'ilike', 'On channel status'),
        ], order='id desc', limit=1)
        self.assertIn('"RecordingUrl": "{}"'.format(REDACTED),
                      debug_record.message)
        self.assertNotIn('X-Amz-Signature', debug_record.message)


@tagged('post_install', '-at_install')
class TestTelnyxRecordingLinks(TelnyxTestCommon):
    """Telnyx signs every recording link for 10 minutes only.

    The player must point at the proxy route (no API call while rendering)
    and a fresh link must be requested when the audio is actually fetched.
    """

    STALE_URL = (
        'https://s3.eu-central-1.amazonaws.com/telephony-recorder-prod-fr5/'
        'rec.mp3?X-Amz-Expires=600&X-Amz-Signature=stale')
    FRESH_URL = (
        'https://s3.eu-central-1.amazonaws.com/telephony-recorder-prod-fr5/'
        'rec.mp3?X-Amz-Expires=600&X-Amz-Signature=fresh')

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.call = cls.env['connect.call'].create({
            'caller': '+15550001111',
            'called': '+15550002222',
            'direction': 'incoming',
            'status': 'completed',
        })
        cls.channel = cls.env['connect.channel'].create({
            'call': cls.call.id,
            'sid': 'v3:voicemail-call-sid',
            'caller': cls.call.caller,
            'called': cls.call.called,
            'technical_direction': 'inbound',
            'status': 'completed',
            'call_type': 'phone',
        })

    def _recording(self, **vals):
        values = {
            'sid': '3f8a7c2e-0b1d-4e5f-9a6b-7c8d9e0f1a2b',
            'telnyx_recording_id': '3f8a7c2e-0b1d-4e5f-9a6b-7c8d9e0f1a2b',
            'media_url': self.STALE_URL,
        }
        values.update(vals)
        return self.env['connect.recording'].with_context(
            skip_transcription=True).create(values)

    def _patch_api(self, **kwargs):
        return patch.object(
            type(self.settings), '_telnyx_api_request', autospec=True,
            **kwargs)

    def test_player_points_at_proxy_without_api_call(self):
        recording = self._recording()
        proxy_url = '/connect/recording/{}'.format(recording.id)
        with self._patch_api(side_effect=AssertionError('API called')) as api:
            for proxy_recordings in (False, True):
                self.settings.set_param('proxy_recordings', proxy_recordings)
                compat.invalidate_recordset(recording, ['recording_widget'])
                self.assertIn(proxy_url, recording.recording_widget)
                self.assertNotIn('X-Amz-Signature', recording.recording_widget)
            compat.invalidate_recordset(self.call, ['recording_widget'])
            recording.call = self.call
            self.assertIn(proxy_url, self.call.recording_widget)
        api.assert_not_called()

    def test_download_requests_fresh_link(self):
        recording = self._recording()
        with self._patch_api(return_value={
                'data': {'download_urls': {'mp3': self.FRESH_URL}}}) as api:
            self.assertEqual(
                recording._get_media_download_url(), self.FRESH_URL)
        api.assert_called_once_with(
            self.settings, 'GET', 'recordings/{}'.format(
                recording.telnyx_recording_id))

    def test_download_rejects_another_recording_or_unconfirmed_link(self):
        recording = self._recording()
        valid = {'id': recording.telnyx_recording_id, 'download_urls': {'mp3': self.FRESH_URL}}
        for response in ({'data': dict(valid, id='other')}, {'data': dict(valid, errors=['failed'])},
                         {'data': dict(valid, download_urls={'mp3': self.FRESH_URL, 'error': 'failed'})},
                         {'data': dict(valid, download_urls={'mp3': self.FRESH_URL, 'errors': ['failed']})},
                         {'data': valid, 'error': 'refused'}):
            with self._patch_api(return_value=response):
                self.assertFalse(recording._get_media_download_url())
        with self._patch_api(return_value={'data': valid}):
            self.assertEqual(recording._get_media_download_url(), self.FRESH_URL)

    def test_download_falls_back_to_stored_link_on_api_error(self):
        recording = self._recording()
        with self._patch_api(side_effect=ValidationError('down')):
            self.assertEqual(
                recording._get_media_download_url(), self.STALE_URL)

    def test_proxy_path_is_never_used_as_a_download_url(self):
        recording = self._recording(media_url='/connect/recording/123')
        with self._patch_api(side_effect=ValidationError('down')):
            self.assertFalse(recording._get_media_download_url())

    def test_attachment_recording_is_served_from_odoo(self):
        recording = self._recording(
            recording_attachment='YXVkaW8=', recording_filename='ai.mp3')
        with self._patch_api(side_effect=AssertionError('API called')):
            self.assertEqual(
                recording._get_media_src(False),
                recording.get_attachment_media_url())
            self.assertEqual(
                recording._get_media_download_url(), self.STALE_URL)

    def test_other_provider_recording_keeps_core_behavior(self):
        recording = self._recording(
            sid='RE0123', telnyx_recording_id=False,
            media_url='https://api.twilio.com/RE0123')
        self.settings.set_param('proxy_recordings', False)
        with self._patch_api(side_effect=AssertionError('API called')):
            self.assertEqual(
                recording._get_media_src(False),
                'https://api.twilio.com/RE0123')
            self.assertEqual(
                recording._get_media_download_url(),
                'https://api.twilio.com/RE0123')

    def test_voicemail_stores_recording_id_and_refreshes_link(self):
        self.env['connect.call']._on_telnyx_vm_recording_status({
            'CallSid': self.channel.sid,
            'RecordingSid': 'vm-recording-1',
            'RecordingUrl': self.STALE_URL,
            'RecordingDuration': '7',
        })
        self.assertEqual(
            self.call.telnyx_voicemail_recording_id, 'vm-recording-1')
        self.assertEqual(self.call.voicemail_url, '/connect/voicemail/%d' % self.call.id)
        with self._patch_api(side_effect=ValidationError('down')):
            self.assertFalse(self.call._get_voicemail_download_url())
        self.settings.set_param('proxy_recordings', False)
        with self._patch_api(side_effect=AssertionError('API called')):
            compat.invalidate_recordset(self.call, ['voicemail_widget'])
            self.assertIn(
                '/connect/voicemail/{}'.format(self.call.id),
                self.call.voicemail_widget)
        with self._patch_api(return_value={
                'data': {'download_urls': {'mp3': self.FRESH_URL}}}) as api:
            self.assertEqual(
                self.call._get_voicemail_download_url(), self.FRESH_URL)
        api.assert_called_once_with(
            self.settings, 'GET', 'recordings/vm-recording-1')


@tagged('post_install', '-at_install')
class TestTelnyxRecordingProxy(HttpCase):
    """The proxy route downloads through a link requested at playback."""

    FRESH_URL = 'https://s3.example.test/rec.mp3?X-Amz-Signature=fresh'

    def test_proxy_route_serves_fresh_link(self):
        recording = self.env['connect.recording'].with_context(
            skip_transcription=True).create({
                'sid': '3f8a7c2e-0b1d-4e5f-9a6b-7c8d9e0f1a2b',
                'telnyx_recording_id': '3f8a7c2e-0b1d-4e5f-9a6b-7c8d9e0f1a2b',
                'media_url': 'https://s3.example.test/rec.mp3'
                             '?X-Amz-Signature=stale',
            })
        settings = self.env['connect.settings']
        served = []

        def serve(controller, media_url):
            served.append(media_url)
            return 'audio'

        from odoo.addons.connect.controllers.main import ConnectController
        self.authenticate('admin', 'admin')
        with patch.object(
                type(settings), '_telnyx_get_recording_download_url',
                autospec=True, return_value=self.FRESH_URL), \
                patch.object(ConnectController, '_serve_media', serve):
            response = self.url_open(
                '/connect/recording/{}'.format(recording.id))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(served, [self.FRESH_URL])
