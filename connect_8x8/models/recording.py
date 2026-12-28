# -*- coding: utf-8 -*-
import base64
import logging
from datetime import timedelta

import requests
from psycopg2.extensions import TransactionRollbackError

from odoo import fields, models, api
from odoo.tools import config

from odoo.addons.connect.models.settings import debug

from .utils import format_eightx8_debug_payload

logger = logging.getLogger(__name__)

# After a failed callback the file is uploaded, only the VRU webhook is missing.
RECORDING_READY_STATUSES = (
    'UPLOAD_COMPLETED', 'CALLBACK_COMPLETED', 'CALLBACK_FAILED')
RECORDING_FAILED_STATUSES = ('PROCESSING_FAILED', 'UPLOAD_FAILED')
MAX_RECORDING_ATTEMPTS = 10
MAX_RECORDING_BYTES = 100 * 1024 * 1024


class Recording(models.Model):
    """8x8 recordings.

    8x8 does not host recordings: with recording enabled on the account it
    pushes the file to the customer's own S3 bucket or SFTP server
    (recording push config) and reports the external URL. Odoo stores
    that URL and, when the URL is publicly readable, downloads the audio
    into an attachment so playback and transcription work offline.
    """
    _inherit = 'connect.recording'

    eightx8_recording_id = fields.Char(
        string='8x8 Recording ID', readonly=True, copy=False, index=True)

    @api.model
    def _eightx8_download(self, url):
        """The audio, None when the file cannot be downloaded, or False when
        a later attempt can succeed."""
        audio = bytearray()
        try:
            with requests.get(url, stream=True, timeout=30) as response:
                response.raise_for_status()
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    audio.extend(chunk)
                    if len(audio) > MAX_RECORDING_BYTES:
                        logger.warning('8x8 recording exceeds the download limit.')
                        return None
        except requests.RequestException as e:
            # The URL and the exception text can carry a signature.
            logger.info('8x8 recording is not downloadable (%s).', type(e).__name__)
            temporary = isinstance(e, (
                requests.ConnectionError, requests.Timeout,
                requests.exceptions.ChunkedEncodingError))
            if e.response is not None and e.response.status_code >= 500:
                temporary = True
            return False if temporary else None
        return bytes(audio)

    def _eightx8_fetch_session_recordings(self, call):
        """Store the recordings 8x8 reports for a call's session.

        Returns (fetched, done): ``done`` is True once every recording is
        in a final state so the cron stops polling.
        """
        settings = self.env['connect.settings']
        if not call.eightx8_session_id:
            return 0, True
        response = settings._eightx8_voice_request(
            'GET', 'recordings/{}'.format(call.eightx8_session_id),
            raise_exc=False)
        if response is False:
            return 0, False
        items = response.get('recordings') or []
        if not items:
            # 8x8 may list the recording some time after the call ends.
            return 0, False
        fetched = 0
        done = True
        for item in items:
            status = (item.get('status') or '').upper()
            rec_id = item.get('recordingId')
            url = item.get('externalFileUrl')
            if status in RECORDING_FAILED_STATUSES:
                continue
            if status not in RECORDING_READY_STATUSES or not rec_id or not url:
                done = False
                continue
            if self.sudo().search([('sid', '=', rec_id)], limit=1):
                continue
            audio = self._eightx8_download(url)
            if audio is False and call.eightx8_recording_attempts < MAX_RECORDING_ATTEMPTS:
                # The last attempt stores the link without the audio.
                done = False
                continue
            first_channel = call.channels.sorted(key='id')[:1]
            extension = 'mp3' if '.mp3' in url.lower() else 'wav'
            values = {
                'sid': rec_id,
                'eightx8_recording_id': rec_id,
                'call_sid': first_channel.sid if first_channel else call.eightx8_session_id,
                'call': call.id,
                'channel': first_channel.id,
                'partner': call.partner.id,
                # Employees may only open recordings that name them.
                'called_user': (call.answered_user or call.called_users[:1]).id,
                'caller_number': call.caller,
                'called_number': call.called,
                'duration': int(item.get('duration') or call.duration or 0),
                'status': status.lower(),
                'source': '8x8',
                'media_url': url,
            }
            if audio:
                values.update({
                    'recording_attachment': base64.b64encode(audio),
                    'recording_filename': '{}.{}'.format(rec_id, extension),
                })
            self.sudo().create(values)
            fetched += 1
            debug(self, 'Stored 8x8 recording {} for call {}.'.format(
                rec_id, call.id))
        return fetched, done

    @api.model
    def eightx8_fetch_pending_recordings(self, limit=20):
        """Cron: pick up recordings of recently ended recorded sessions."""
        # Installed scheduled actions call this name, so it stays public.
        self.env['connect.settings']._eightx8_require_admin()
        settings = self.env['connect.settings'].sudo()
        if not settings.get_param('eightx8_api_key'):
            return False
        calls = self.env['connect.call'].sudo().search([
            ('eightx8_recording_pending', '=', True),
            ('eightx8_session_id', '!=', False),
            ('eightx8_session_status', '!=', False),
            ('create_date', '>', fields.Datetime.now() - timedelta(days=30)),
        ], order='eightx8_recording_attempts, id', limit=limit)
        for call in calls:
            try:
                # One failed recording must not undo the others.
                with self.env.cr.savepoint():
                    _fetched, done = self._eightx8_fetch_session_recordings(call)
            except TransactionRollbackError:
                raise
            except Exception:
                logger.exception(
                    '8x8 recording fetch failed for call %s:', call.id)
                done = False
            if done or call.eightx8_recording_attempts >= MAX_RECORDING_ATTEMPTS:
                call.write({'eightx8_recording_pending': False})
            else:
                call.write({
                    'eightx8_recording_attempts': call.eightx8_recording_attempts + 1})
            # Keep finished downloads when a later one fails or the cron runs
            # out of time. The test cursor forbids commit.
            if not config['test_enable']:
                self.env.cr.commit()
        return True

    @api.model
    def _on_eightx8_recording_status(self, payload):
        """VRU webhook: a recording was uploaded, fetch it right away."""
        self = self.sudo()
        debug(self, 'On recording status: {}'.format(
            format_eightx8_debug_payload(payload)))
        session_id = payload.get('sessionId')
        call = self.env['connect.call'].sudo().search(
            [('eightx8_session_id', '=', session_id)], limit=1) if session_id else False
        if not call and session_id:
            channel = self.env['connect.channel'].sudo().search(
                [('eightx8_session_id', '=', session_id)], limit=1)
            call = channel.call
        if not call:
            logger.warning('8x8 recording for unknown session %s', session_id)
            return False
        # The cron may have used its attempts before the upload finished.
        call.write({
            'eightx8_recording_pending': True, 'eightx8_recording_attempts': 0})
        try:
            with self.env.cr.savepoint():
                _fetched, done = self._eightx8_fetch_session_recordings(call)
            if done:
                call.write({'eightx8_recording_pending': False})
        except TransactionRollbackError:
            raise
        except Exception:
            logger.exception('8x8 recording fetch failed:')
        return True
