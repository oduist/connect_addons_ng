# -*- coding: utf-8 -*-
import base64
import logging
from contextlib import closing

import requests

from odoo import fields, models, api

from odoo.addons.connect.models.settings import debug

from .utils import format_telnyx_debug_payload

logger = logging.getLogger(__name__)

MAX_AI_RECORDING_BYTES = 100 * 1024 * 1024


class Recording(models.Model):
    _inherit = 'connect.recording'

    telnyx_recording_id = fields.Char(
        string='Telnyx Recording ID', readonly=True, copy=False, index=True,
    )

    def _uses_provider_transcript(self):
        return self.source == 'telnyx-ai' or super()._uses_provider_transcript()

    def telnyx_attach_ai_audio(self, call_control_id):
        """Attach the Telnyx AI call recording without re-transcribing it."""
        self.ensure_one()
        if self.recording_attachment or not call_control_id:
            return self
        response = self.env['connect.settings'].sudo()._telnyx_api_request(
            'GET', 'recordings', params={
                'filter[call_control_id]': call_control_id,
                'page[size]': 10,
            },
        )
        recordings = response.get('data', response)
        if not isinstance(recordings, list):
            return self
        recording = next(
            (
                item for item in recordings
                if item.get('status') == 'completed'
                and item.get('call_control_id') == call_control_id
            ),
            None,
        )
        if not recording:
            return self
        urls = recording.get('download_urls') or {}
        media_url = urls.get('mp3') or urls.get('wav')
        if not media_url:
            return self
        recording_id = recording.get('id') or ''
        extension = 'mp3' if urls.get('mp3') else 'wav'
        self._telnyx_store_audio(media_url, recording_id, extension, {
            'telnyx_recording_id': recording_id,
            'duration': int(recording.get('duration_millis') or 0) // 1000,
        })
        return self

    @api.model
    def _telnyx_download_audio(self, media_url):
        if not media_url or not media_url.startswith('https://'):
            raise ValueError('Missing secure Telnyx recording URL.')
        with closing(requests.get(media_url, stream=True, timeout=30)) as response:
            response.raise_for_status()
            content_length = int(response.headers.get('Content-Length') or 0)
            if content_length > MAX_AI_RECORDING_BYTES:
                raise ValueError('Telnyx recording exceeds the download limit.')
            audio = bytearray()
            for chunk in response.iter_content(chunk_size=64 * 1024):
                if chunk:
                    audio.extend(chunk)
                if len(audio) > MAX_AI_RECORDING_BYTES:
                    raise ValueError('Telnyx recording exceeds the download limit.')
        if not audio or (content_length and len(audio) != content_length):
            raise ValueError('Incomplete Telnyx recording.')
        return base64.b64encode(audio)

    def _telnyx_store_audio(self, media_url, recording_id, extension, extra=None):
        """Download a provider-issued URL into this recording's protected attachment."""
        self.ensure_one()
        self.with_context(
            skip_transcription=True, tracking_disable=True,
        ).write({
            **(extra or {}),
            'recording_attachment': self._telnyx_download_audio(media_url),
            'recording_filename': '{}.{}'.format(
                recording_id or self.sid or 'telnyx-ai', extension),
            'media_url': False,
        })

    def _telnyx_refreshes_link(self):
        """True when the audio stays at Telnyx behind a short-lived link."""
        self.ensure_one()
        return bool(
            self.telnyx_recording_id and self.media_url
            and not self.recording_attachment)

    def _get_media_src(self, proxy_recordings):
        # The stored media_url is a signed link valid for 10 minutes. Always
        # point the player at the proxy route, which requests a fresh link on
        # playback; no Telnyx API call happens while a list or form renders.
        if self._telnyx_refreshes_link():
            return '/connect/recording/{}'.format(self.id)
        return super()._get_media_src(proxy_recordings)

    def _get_media_download_url(self):
        if not self._telnyx_refreshes_link():
            return super()._get_media_download_url()
        try:
            return self.env['connect.settings'].sudo()\
                ._telnyx_get_recording_download_url(self.telnyx_recording_id)
        except Exception as e:
            logger.warning(
                'Cannot refresh Telnyx recording link for recording %s: %s',
                self.id, e)
            return super()._get_media_download_url()

    @api.model
    def telnyx_prepare_data(self, rec):
        """Map a Telnyx recording resource to connect.recording values."""
        urls = getattr(rec, 'download_urls', None)
        media_url = ''
        if urls:
            media_url = getattr(urls, 'mp3', None) or getattr(urls, 'wav', None) or ''
        data = {
            'sid': rec.id,
            'telnyx_recording_id': rec.id,
            'media_url': media_url,
            'duration': int(getattr(rec, 'duration_millis', 0) or 0) // 1000,
            'source': getattr(rec, 'source', None) or '',
            'status': getattr(rec, 'status', None) or '',
        }
        call_sid = (
            getattr(rec, 'call_control_id', None)
            or getattr(rec, 'call_leg_id', None)
            or ''
        )
        channel = self.env['connect.channel']
        if call_sid:
            channel = channel.search([('sid', '=', call_sid)], limit=1)
        if channel and channel.call:
            data.update({
                'call_sid': call_sid,
                'call': channel.call.id,
                'channel': channel.id,
            })
        return data

    @api.model
    def _on_telnyx_recording_status(self, params):
        self = self.sudo()
        debug(
            self,
            'On recording status: %s' % format_telnyx_debug_payload(params),
        )
        existing = self.search([
            ('telnyx_recording_id', '=', params['RecordingSid']),
            ('sid', '=', params['RecordingSid']),
        ], limit=1)
        if existing and (existing._uses_provider_transcript()
                         or (existing.status == 'completed' and existing.media_url)):
            return True
        data = {
            'sid': params['RecordingSid'],
            'telnyx_recording_id': params['RecordingSid'],
            'call_sid': params['CallSid'],
            'media_url': params.get('RecordingUrl'),
            'duration': params.get('RecordingDuration'),
            'status': params.get('RecordingStatus'),
        }
        channel = self.env['connect.channel'].search(
            [('sid', '=', params['CallSid'])], limit=1
        )
        called_user = (
            channel.search(
                [
                    '|',
                    ('sid', '=', params['CallSid']),
                    ('parent_channel', '=', channel.id),
                    ('called_user', '!=', False),
                ],
                limit=1,
            ).called_user
        )
        if channel:
            call = channel.call
            data['channel'] = channel.id
            data['call'] = call.id
            data['partner'] = call.partner.id
            data['called_user'] = called_user.id
            data['caller_number'] = call.caller
            data['called_number'] = call.called
        # Fetch the recording resource for the durable download URL
        try:
            client = self.env['connect.settings'].get_telnyx_client()
            recording = client.recordings.retrieve(data['sid'])
            resource = self.telnyx_prepare_data(recording.data)
            if not resource.get('media_url'):
                resource.pop('media_url', None)
            data.update(resource)
        except Exception as e:
            logger.exception('Recording fetch error: %s', e)
        if existing:
            existing.write(data)
        else:
            self.create(data)
        return True
