# -*- coding: utf-8 -*-
import logging
import re
from contextlib import closing

import requests

from psycopg2.errors import UniqueViolation
from odoo import fields, models, api, release
if release.version_info[0] >= 19:
    from odoo.models import Constraint
from odoo.tools.binary import BinaryBytes

from odoo.addons.connect.models.settings import debug

from .utils import format_telnyx_debug_payload, has_errors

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

    @api.private
    def telnyx_attach_ai_audio(self, call_control_id):
        """Attach the Telnyx AI call recording without re-transcribing it."""
        self.ensure_one()
        if self.telnyx_redaction_scope or self.telnyx_media_purged or self.recording_attachment or not call_control_id:
            return self
        response = self.env['connect.settings'].sudo()._telnyx_api_request(
            'GET', 'recordings', params={
                'filter[call_control_id]': call_control_id,
                'page[size]': 10,
            },
        )
        recordings = response.get('data') if not has_errors(response) else None
        if not isinstance(recordings, list):
            return self
        recording = next(
            (
                item for item in recordings
                if not has_errors(item) and item.get('status') == 'completed'
                and isinstance(item.get('id'), str) and re.fullmatch(r'[A-Za-z0-9_:-]{1,256}', item['id'])
                and item.get('call_control_id') == call_control_id
            ),
            None,
        )
        if not recording:
            return self
        urls = recording.get('download_urls')
        if not isinstance(urls, dict) or has_errors(urls):
            return self
        media_url = urls.get('mp3') or urls.get('wav')
        if not isinstance(media_url, str) or not media_url:
            return self
        recording_id = recording['id']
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
        return BinaryBytes(bytes(audio))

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
        # Do not request a provider URL while a list or form renders.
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
                self.id, type(e).__name__)
            # Older imports can still have a direct URL.
            return self.media_url if self.media_url.startswith('https://') else ''

    @api.model
    @api.private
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
        if len(channel) != 1:
            return True
        # The signed form does not cover the callback path. Never expose
        # a mailbox event as an ordinary recording on the shared call.
        call = channel.call
        if ((channel.telnyx_redaction_scope or call._redaction_scope() or self.env['connect.settings']._redaction())
                and not call._telnyx_signed_event()):
            return True
        if (call.telnyx_mailbox_sid == sid or self.env['connect.telnyx.voicemail'].search_count([
                ('recording_id', '=', rid)], limit=1)):
            return True
        existing = self.search([('telnyx_recording_id', '=', rid)], limit=1)
        if existing and (existing.telnyx_media_purged or existing._uses_provider_transcript()
                         or existing.channel != channel):
            return True
        delivered = existing and existing.status == 'completed' and existing.media_url
        if status != 'completed':
            if call and not delivered:
                channel._telnyx_recording_event(rid, status)
            return True
        try:
            duration = max(0, int(params.get('RecordingDuration') or 0))
        except (ValueError, TypeError):
            return True
        if delivered:
            # A retry may supply the missing duration without restarting capture or analysis.
            if duration and not existing.duration and existing.telnyx_callback_key == rid and existing.call == call:
                existing.duration = duration
            return True
        if not call:
            channel._telnyx_link_callback()
            call = channel.call
            if not call:
                return True
        channel._telnyx_recording_event(rid, status)
        # A ringing sibling may be a different employee. Only a connected
        # child can own a recording made on its parent.
        connected = call.channels.filtered(
            lambda leg: leg.parent_channel == channel and leg.called_user
            and leg.status in ('in-progress', 'completed'))
        called = channel.called_user
        # A transfer reuses the parent SID for a different conversation.
        # Its recipient may be external or their SIP event may still be in flight.
        if not called and len(connected) == 1 and not call.channels.filtered('telnyx_forward_status'):
            called = connected.called_user
        data = {
            'sid': rid, 'telnyx_recording_id': rid, 'telnyx_callback_key': rid,
            'call_sid': sid, 'channel': channel.id, 'call': call.id,
            'partner': call.partner.id, 'called_user': called.id,
            'caller_number': call.caller, 'called_number': call.called,
            'media_url': False, 'duration': duration, 'status': status,
            'source': params.get('RecordingSource') or 'call',
        }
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
        # Signed download URLs are short-lived credentials. Persist only
        # the authenticated Odoo path and resolve the resource on demand.
        existing.media_url = '/connect/recording/%d' % existing.id
        existing._queue_telnyx_archive()
        return True
