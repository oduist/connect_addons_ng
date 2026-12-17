# -*- coding: utf-8 -*-
import base64
import logging
import re

import requests

from psycopg2.errors import UniqueViolation
from odoo import fields, models, api, release
if release.version_info[0] >= 19:
    from odoo.models import Constraint

from odoo.addons.connect.models.settings import debug

from .utils import format_telnyx_debug_payload

logger = logging.getLogger(__name__)

MAX_AI_RECORDING_BYTES = 100 * 1024 * 1024


class Recording(models.Model):
    _inherit = 'connect.recording'

    telnyx_recording_id = fields.Char(
        string='Telnyx Recording ID', readonly=True, copy=False, index=True,
    )

    # The key is populated only on new callbacks. Legacy imports and AI
    # recordings can have duplicate or missing provider metadata.
    telnyx_callback_key = fields.Char(copy=False, readonly=True, groups='connect.group_admin')
    if release.version_info[0] >= 19:
        _telnyx_callback_unique = Constraint(
            'UNIQUE(telnyx_callback_key)', 'This Telnyx recording was already delivered.')
    else:
        _sql_constraints = [('telnyx_callback_unique', 'UNIQUE(telnyx_callback_key)',
                             'This Telnyx recording was already delivered.')]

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
        response = requests.get(media_url, stream=True, timeout=30)
        response.raise_for_status()
        content_length = int(response.headers.get('Content-Length') or 0)
        if content_length > MAX_AI_RECORDING_BYTES:
            raise ValueError('Telnyx AI recording exceeds the download limit.')
        audio = bytearray()
        for chunk in response.iter_content(chunk_size=64 * 1024):
            if not chunk:
                continue
            audio.extend(chunk)
            if len(audio) > MAX_AI_RECORDING_BYTES:
                raise ValueError(
                    'Telnyx AI recording exceeds the download limit.')
        recording_id = recording.get('id') or ''
        extension = 'mp3' if urls.get('mp3') else 'wav'
        self.with_context(
            skip_transcription=True, tracking_disable=True,
        ).write({
            'telnyx_recording_id': recording_id,
            'recording_attachment': base64.b64encode(bytes(audio)),
            'recording_filename': '{}.{}'.format(
                recording_id or self.sid or 'telnyx-ai', extension),
            'duration': int(
                recording.get('duration_millis') or 0) // 1000,
            'media_url': False,
        })
        return self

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
        rid, sid = params.get('RecordingSid'), params.get('CallSid')
        status = params.get('RecordingStatus') or 'completed'
        if (not sid or not re.fullmatch(r'[A-Za-z0-9_:-]{1,256}', rid or '')
                or status not in ('in-progress', 'completed', 'absent')):
            return True
        channel = self.env['connect.channel'].search([('sid', '=', sid)], limit=2)
        if len(channel) != 1 or not channel.call:
            return True
        # The signed form does not cover the callback path. Never expose
        # a mailbox event as an ordinary recording on the shared call.
        call = channel.call
        if (call.telnyx_mailbox_sid == sid or self.env['connect.telnyx.voicemail'].search_count([
                ('recording_id', '=', rid)], limit=1)):
            return True
        existing = self.search([('telnyx_recording_id', '=', rid)], limit=1)
        if existing and (existing._uses_provider_transcript() or existing.channel != channel
                         or existing.status == 'completed' and existing.media_url):
            return True
        channel._telnyx_recording_event(rid, status)
        if status != 'completed':
            return True
        try:
            duration = max(0, int(params.get('RecordingDuration') or 0))
        except (ValueError, TypeError):
            return True
        # A ringing sibling may be a different employee. Only a connected
        # child can own a recording made on its parent.
        connected = call.channels.filtered(
            lambda leg: leg.parent_channel == channel and leg.called_user
            and leg.status in ('in-progress', 'completed'))
        called = channel.called_user
        if not called and len(connected) == 1:
            called = connected.called_user
        data = {
            'sid': rid, 'telnyx_recording_id': rid, 'telnyx_callback_key': rid,
            'call_sid': sid, 'channel': channel.id, 'call': call.id,
            'partner': call.partner.id, 'called_user': called.id,
            'caller_number': call.caller, 'called_number': call.called,
            'media_url': params.get('RecordingUrl'), 'duration': duration, 'status': status,
        }
        try:
            client = self.env['connect.settings'].get_telnyx_client()
            recording = client.recordings.retrieve(rid)
            resource = self.telnyx_prepare_data(recording.data)
            # API leg UUIDs may differ from TeXML SIDs. Keep the signed
            # callback's identity and use the API only for media metadata.
            if resource['sid'] == rid:
                for key in ('media_url', 'duration', 'source'):
                    if resource.get(key):
                        data[key] = resource[key]
        except Exception:
            logger.warning('No Telnyx recording metadata for channel %s', channel.id)
        if existing:
            existing.write(data)
        else:
            try:
                with self.env.cr.savepoint():
                    existing = self.create(data)
            except UniqueViolation as exc:
                if not exc.diag.constraint_name.endswith('telnyx_callback_unique'):
                    raise
                return True
        existing._queue_telnyx_archive()
        return True
