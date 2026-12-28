# -*- coding: utf-8 -*-
import base64
import json
import logging

from psycopg2.extensions import TransactionRollbackError

from odoo import fields, models, api
from odoo.exceptions import ValidationError

from odoo.addons.connect.models.settings import debug

logger = logging.getLogger(__name__)

# Give up on a recording download after this many failed attempts.
MAX_DOWNLOAD_ATTEMPTS = 10


class Recording(models.Model):
    """Infobip recordings are attachment-first (ADR-036): the file download
    requires the App API key, so media_url stays empty and a cron pulls the
    bytes into recording_attachment. Playback, transcription and the proxy
    all ride the attachment path in core."""
    _inherit = 'connect.recording'

    infobip_file_id = fields.Char(readonly=True)
    infobip_download_pending = fields.Boolean(default=False)
    infobip_download_attempts = fields.Integer(default=0)

    @api.model
    def _on_infobip_recording(self, event):
        """Handle CALL/DIALOG_RECORDING_READY: create the recording
        rows; the actual file download happens in infobip_fetch_pending."""
        self = self.sudo()
        debug(self, 'On Infobip recording: %s' % json.dumps(event, indent=2))
        properties = event.get('properties') or {}
        recording = (properties.get('recording')
                     or properties.get('callRecording')
                     or properties.get('dialogRecording') or {})
        files = recording.get('files') or recording.get('composedFiles') or []
        if not files and recording.get('fileId'):
            files = [recording]
        call_id = event.get('callId') or recording.get('callId')
        dialog_id = (event.get('dialogId') or properties.get('dialogId')
                     or recording.get('dialogId'))
        if files:
            self._infobip_store_files(files, call_id, dialog_id, recording)
            return True
        # Without composition a dialog recording has separate files per leg.
        for leg in recording.get('callRecordings') or []:
            self._infobip_store_files(
                leg.get('files') or [], leg.get('callId') or call_id,
                dialog_id, leg)
        return True

    @api.model
    def _infobip_store_files(self, files, call_id, dialog_id, recording):
        Channel = self.env['connect.channel']
        channel = Channel.search([('sid', '=', call_id)], limit=1) if call_id \
            else Channel
        if not channel and dialog_id:
            # Dialog recordings: attach to the parent (first) leg.
            channel = Channel.search(
                [('infobip_dialog_id', '=', dialog_id)],
                order='id asc', limit=1)
        if not channel:
            logger.warning(
                'Infobip recording event without a known channel '
                '(callId=%s, dialogId=%s).', call_id, dialog_id)
            return
        call = channel.call
        called_user = Channel.search(
            [
                '|',
                ('sid', '=', channel.sid),
                ('parent_channel', '=', channel.id),
                ('called_user', '!=', False),
            ],
            limit=1,
        ).called_user
        for item in files:
            file_id = (item.get('fileId') or item.get('id'))
            if not file_id:
                continue
            if self.search_count([('infobip_file_id', '=', file_id)]):
                continue
            duration = item.get('duration') or recording.get('duration') or 0
            data = {
                'sid': file_id,
                'infobip_file_id': file_id,
                'call_sid': channel.sid,
                'channel': channel.id,
                'call': call.id,
                'partner': call.partner.id,
                'called_user': called_user.id,
                'caller_number': call.caller,
                'called_number': call.called,
                'duration': int(duration),
                'status': 'completed',
                'infobip_download_pending': True,
            }
            # skip_transcription: the core create() must not queue the
            # transcription before the bytes are downloaded; the fetch
            # cron sets transcription_pending itself.
            self.with_context(skip_transcription=True).create(data)

    @api.model
    def infobip_fetch_pending(self, limit=10):
        """Cron: download pending recording files with the API key into
        recording_attachment, then queue transcription. Runs out of the
        webhook path; each record commits independently."""
        # Odoo 15 has no api.private. The cron runs as superuser.
        self.env['connect.settings']._infobip_require_admin()
        Settings = self.env['connect.settings']
        if not Settings.sudo().get_param('infobip_api_key'):
            return
        pending = self.sudo().search(
            [('infobip_download_pending', '=', True)],
            order='infobip_download_attempts, id', limit=limit)
        transcript_calls = Settings.sudo().get_param('transcript_calls')
        for rec in pending:
            attempts = rec.infobip_download_attempts + 1
            try:
                if attempts > MAX_DOWNLOAD_ATTEMPTS:
                    # Every attempt ended with the worker, not with an error.
                    raise ValidationError('The download never finished.')
                # A file that exceeds a worker limit rolls back this
                # transaction. Keep the attempt, or the same file is first in
                # every run.
                rec.infobip_download_attempts = attempts
                self.env.cr.commit()
                data = Settings._infobip_api_request_raw(
                    'GET', '/calls/1/recordings/files/{}'.format(
                        rec.infobip_file_id))
                if not data:
                    raise ValidationError('The recording file is empty.')
                rec.write({
                    'recording_attachment': base64.b64encode(data),
                    'recording_filename': '{}.wav'.format(
                        rec.infobip_file_id),
                    'infobip_download_pending': False,
                    'transcription_pending': bool(
                        transcript_calls and rec._auto_transcribe()),
                })
                # A conflict must be raised here, not by the commit below.
                self.flush()
                debug(self, 'Infobip recording {} downloaded ({} bytes).'.format(
                    rec.id, len(data)))
            except TransactionRollbackError:
                # Another transaction changed the row. The next run retries.
                self.env.cr.rollback()
                continue
            except Exception as e:
                if attempts >= MAX_DOWNLOAD_ATTEMPTS:
                    rec.infobip_download_pending = False
                    logger.error(
                        'Giving up on Infobip recording %s after %s '
                        'attempts: %s', rec.id, attempts, e)
                else:
                    logger.warning(
                        'Infobip recording %s download failed (attempt '
                        '%s): %s', rec.id, attempts, e)
            # The cron owns its transaction; per-record commits keep one
            # failure from rolling back the batch (core cron pattern).
            self.env.cr.commit()
