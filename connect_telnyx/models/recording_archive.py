"""One optional, verified recording archive per company."""
from odoo.addons.connect import compat
import json
import logging
import secrets
from urllib.parse import quote, urlsplit
from uuid import uuid4

import requests

from odoo import api, fields, models, tools
from odoo.exceptions import AccessError, UserError, ValidationError

from . import gcs
from .utils import has_errors

_logger = logging.getLogger(__name__)
ADMIN = 'connect.group_admin'
PREFIX = 'connect_telnyx.archive.'
INTERNAL = object()
ARCHIVE_FIELDS = {'telnyx_archive_state', 'telnyx_archive_object', 'telnyx_archive_error', 'telnyx_archive_purge'}


class ArchiveSettings(models.Model):
    _inherit = 'connect.settings'

    telnyx_archive_company_id = fields.Many2one(
        'res.company', compute='_compute_archive_status', groups=ADMIN, string='Current company')
    telnyx_archive_project = fields.Char(
        company_dependent=True, groups=ADMIN, string='Google project ID')
    telnyx_archive_bucket = fields.Char(
        company_dependent=True, groups=ADMIN, string='Private bucket')
    telnyx_archive_enabled = fields.Boolean(
        company_dependent=True, groups=ADMIN, string='Archive new conversations')
    telnyx_archive_cleanup = fields.Boolean(
        company_dependent=True, groups=ADMIN, string='Also delete archived copies after transcription',
        help='Requires Delete recording after transcription in Connect. Without this confirmation '
             'archived recordings are retained. The original at Telnyx is unaffected.')
    telnyx_archive_verified = fields.Boolean(
        compute='_compute_archive_status', groups=ADMIN, string='Verified destination')

    def _archive_proof(self):
        self.ensure_one()
        return tools.hmac(self.sudo().env, 'connect.telnyx.archive', (
            self._telnyx_installation_key(), self.env.company.id,
            self.telnyx_archive_project, self.telnyx_archive_bucket))

    def _archive_valid(self):
        self.ensure_one()
        if not (self.telnyx_archive_project and self.telnyx_archive_bucket):
            return False
        saved = self.env['ir.config_parameter'].sudo().get_param(PREFIX + str(self.env.company.id))
        return bool(saved and self._telnyx_binding_state() == 'ready'
                    and secrets.compare_digest(saved, self._archive_proof()))

    @api.depends_context('company')
    @api.depends('telnyx_archive_project', 'telnyx_archive_bucket', 'telnyx_api_key')
    def _compute_archive_status(self):
        for rec in self:
            rec.telnyx_archive_company_id = self.env.company
            rec.telnyx_archive_verified = rec._archive_valid()

    @api.constrains('telnyx_archive_enabled', 'telnyx_archive_project', 'telnyx_archive_bucket')
    def _check_archive_enabled(self):
        for rec in self:
            if rec.telnyx_archive_enabled and not rec._archive_valid():
                raise ValidationError('Disable archiving before changing the bucket. Verify it before enabling.')

    def action_telnyx_verify_archive(self):
        self.ensure_one()
        self._telnyx_require_admin()
        compat.check_access(self, 'write')
        self._telnyx_check_binding()
        project, bucket = self.telnyx_archive_project, self.telnyx_archive_bucket
        gcs.validate(project, bucket)
        try:
            gcs.verify(project, bucket)
        except UserError:
            raise
        except Exception as exc:
            raise UserError('Storage check failed. Verify worker credentials, bucket, read, create and delete access.') from exc
        self.env['ir.config_parameter'].sudo().set_param(
            PREFIX + str(self.env.company.id), self._archive_proof())
        compat.invalidate_recordset(self, ['telnyx_archive_verified'])
        return {'type': 'ir.actions.client', 'tag': 'reload'}


class ArchiveRecording(models.Model):
    _inherit = 'connect.recording'

    telnyx_archive_state = fields.Selection([
        ('pending', 'Pending'), ('stored', 'Stored'), ('failed', 'Copy failed'),
        ('removing', 'Removal requested'), ('blocked', 'Removal failed'), ('removed', 'Removed'),
    ], readonly=True, copy=False, index=True, groups=ADMIN, string='Google Cloud Storage')
    telnyx_archive_purge = fields.Boolean(groups=ADMIN, readonly=True, copy=False)
    telnyx_archive_object = compat.Json(groups=ADMIN, readonly=True, copy=False)
    telnyx_archive_error = fields.Char(groups=ADMIN, readonly=True, copy=False, string='Archive issue')

    @api.model_create_multi
    def create(self, vals_list):
        if any(ARCHIVE_FIELDS.intersection(vals) for vals in vals_list):
            raise AccessError('Archive details are managed by the storage worker.')
        return super().create(vals_list)

    def write(self, vals):
        if (ARCHIVE_FIELDS.intersection(vals) and
                self.env.context.get('telnyx_archive_internal') is not INTERNAL):
            raise AccessError('Archive details are managed by the storage worker.')
        return super().write(vals)

    def _archive_settings(self):
        self.ensure_one()
        return self.env['connect.settings'].sudo().with_company(self.company_id).search([], limit=1)

    def _archive_signature(self, location):
        # Even two companies sharing a bucket cannot address each other's
        # objects by changing a recording's company or reusing its metadata.
        return tools.hmac(self.sudo().env, 'connect.telnyx.recording', (
            self.env.cr.dbname, self.env['ir.config_parameter'].sudo().get_param('database.uuid'),
            self.company_id.id, self.id, self.telnyx_recording_id,
            json.dumps(location, sort_keys=True, separators=(',', ':'))))

    def _archive_write(self, state, target=None, error=False):
        self.ensure_one()
        values = {'telnyx_archive_state': state, 'telnyx_archive_error': error}
        if target:
            values['telnyx_archive_object'] = dict(target, proof=self._archive_signature(target))
        self.with_context(telnyx_archive_internal=INTERNAL, tracking_disable=True).write(values)

    def _archive_target(self):
        self.ensure_one()
        data = dict(self.telnyx_archive_object or {})
        proof = data.pop('proof', '')
        if not self.company_id or not proof or not secrets.compare_digest(proof, self._archive_signature(data)):
            raise UserError('Recording or storage identity changed. Check this company and database.')
        return data

    def _archive_eligible(self):
        return bool(not self.telnyx_media_purged and not self.telnyx_redaction_scope
                    and self.company_id and self.call and self.call.telnyx_logged
                    and self.telnyx_callback_key and self.telnyx_callback_key == self.telnyx_recording_id
                    and self.channel and self.channel.call == self.call and self.channel.sid == self.call_sid
                    and self.status == 'completed' and not self.call.telnyx_mailbox_sid
                    and not self.call.telnyx_ai_conversation_id and not self._uses_provider_transcript())

    def _queue_telnyx_archive(self):
        """Called only for completed TeXML recordings. No network I/O."""
        self.ensure_one()
        if self.telnyx_archive_state or not self._archive_eligible():
            return
        settings = self._archive_settings()
        if not settings or not settings.telnyx_archive_enabled:
            return
        target = {
            'project': settings.telnyx_archive_project, 'bucket': settings.telnyx_archive_bucket,
            'name': 'connect/conversations/' + uuid4().hex,
        }
        self._archive_write('pending', target)

    def _archive_source(self):
        """Use only the current provider download after checking both IDs."""
        self.ensure_one()
        if not self._archive_eligible():
            raise UserError('Recording does not match the call.')
        result = self.env['connect.settings'].sudo()._telnyx_api_request(
            'GET', 'recordings/' + quote(self.telnyx_recording_id, safe=''), timeout=12)
        item = result.get('data') if not has_errors(result) else None
        if (not isinstance(item, dict) or item.get('status') != 'completed' or item.get('id') != self.telnyx_recording_id
                or item.get('call_control_id') != self.channel.sid):
            raise UserError('Telnyx did not confirm the recording and channel.')
        urls = item.get('download_urls')
        url = (urls.get('mp3') or urls.get('wav')) if not has_errors(urls) else None
        if not isinstance(url, str) or urlsplit(url).scheme != 'https':
            raise UserError('No secure provider download available.')
        data = bytearray()
        with requests.get(url, timeout=25, stream=True, allow_redirects=False) as response:
            if response.status_code != 200 or int(response.headers.get('Content-Length') or 0) > gcs.LIMIT:
                raise ValueError('Provider download unavailable or too large')
            for chunk in response.iter_content(64 * 1024):
                if len(data) + len(chunk) > gcs.LIMIT:
                    raise ValueError('Recording exceeds archive limit')
                data.extend(chunk)
        return bytes(data), 'audio/mpeg' if urls.get('mp3') else 'audio/wav'

    def _archive_operation(self):
        self.ensure_one()
        destination = self._archive_target()
        settings = self._archive_settings()
        settings._telnyx_check_binding()
        if self.telnyx_archive_state == 'removing':
            if self.telnyx_archive_purge and not (
                    self.call and self.transcript and not self.transcription_error
                    and not self.transcription_pending
                    and settings.delete_recording_after_transcription and settings.telnyx_archive_cleanup):
                self.with_context(telnyx_archive_internal=INTERNAL).telnyx_archive_purge = False
                self._archive_write('stored')
                return
            gcs.remove(destination)
            self._archive_write('removed')
            if self.telnyx_archive_purge:
                self._remove_processed_audio()
        elif self.telnyx_archive_state == 'pending':
            if (not settings.telnyx_archive_enabled or not settings._archive_valid()
                    or settings.telnyx_archive_bucket != destination['bucket']
                    or settings.telnyx_archive_project != destination['project']):
                raise UserError('The verified archive has changed.')
            data, mime = self._archive_source()
            self._archive_write('removing' if self.telnyx_archive_purge else 'stored',
                                gcs.put(destination, data, mime))

    @api.model
    def _cron_telnyx_archive(self, limit=4):
        # Each object has a stable name and generation. A database retry
        # cannot overwrite it or remove a replacement in the same bucket.
        self.flush(['telnyx_archive_state'])
        self.env.cr.execute("""
            SELECT id FROM connect_recording
             WHERE telnyx_archive_state IN ('pending', 'removing')
             ORDER BY id LIMIT %s FOR UPDATE SKIP LOCKED
        """, [limit])
        for (rid,) in self.env.cr.fetchall():
            recording = self.sudo().browse(rid)
            removing = recording.telnyx_archive_state == 'removing'
            try:
                with self.env.cr.savepoint():
                    recording._archive_operation()
            except Exception as exc:
                # Credentials, signed URLs and provider exception bodies
                # never enter the status field or the application log.
                _logger.warning('Archive operation failed on recording %d (%s)', rid, type(exc).__name__)
                recording._archive_write('blocked' if removing else 'failed', error=(
                    'Check the company, storage identity and delete permission.' if removing else
                    'Check the company, verified destination, worker permissions and Telnyx audio.'))

    def _archive_admin(self):
        self.ensure_one()
        self.env['connect.settings']._telnyx_require_admin()
        compat.check_access(self, 'write')
        self.flush()
        self.env.cr.execute('SELECT id FROM connect_recording WHERE id = %s FOR UPDATE', [self.id])
        compat.invalidate_recordset(self)
        self._archive_target()
        self.env['connect.settings']._telnyx_check_binding()

    def action_telnyx_retry_archive(self):
        self._archive_admin()
        if self.telnyx_archive_state not in ('failed', 'blocked'):
            raise UserError('This recording has no failed storage operation.')
        self._archive_write('pending' if self.telnyx_archive_state == 'failed' else 'removing')

    def action_telnyx_remove_archive(self):
        self._archive_admin()
        if self.telnyx_archive_state not in ('stored', 'failed'):
            raise UserError('Select a stored or failed archive copy.')
        # An explicit removal does not depend on the automatic cleanup settings.
        self.with_context(telnyx_archive_internal=INTERNAL).telnyx_archive_purge = False
        self._archive_write('removing')

    def _archive_audio(self):
        self.ensure_one()
        compat.check_access(self, 'read')
        rec = self.sudo()
        if rec.telnyx_archive_state not in ('stored', 'removing', 'blocked'):
            return None
        try:
            target = rec._archive_target()
            rec.env['connect.settings']._telnyx_check_binding()
            return gcs.read(target), target['mime']
        except Exception as exc:
            _logger.warning('Archive read unavailable for recording %d (%s)', self.id, type(exc).__name__)
            return None

    def _fetch_media_to(self, temp_file):
        audio = self._archive_audio()
        if audio:
            temp_file.write(audio[0])
            return
        return super()._fetch_media_to(temp_file)

    def _get_media_src(self, proxy_recordings):
        self.ensure_one()
        if self.sudo().telnyx_archive_state in ('stored', 'removing', 'blocked'):
            return '/telnyx/recording/%d/audio' % self.id
        return super()._get_media_src(proxy_recordings)

    def _delete_after_successful_transcription(self):
        self.ensure_one()
        rec = self.sudo()
        if rec.exists() and rec.telnyx_archive_state and rec.telnyx_archive_state != 'removed':
            settings = rec._archive_settings()
            if (rec.call and rec.transcript and not rec.transcription_error
                    and settings.delete_recording_after_transcription and settings.telnyx_archive_cleanup):
                if rec.telnyx_archive_state == 'stored':
                    rec.with_context(telnyx_archive_internal=INTERNAL).telnyx_archive_purge = True
                    rec._archive_write('removing')
                elif rec.telnyx_archive_state in ('pending', 'failed'):
                    rec.with_context(telnyx_archive_internal=INTERNAL).telnyx_archive_purge = True
            return False
        return super()._delete_after_successful_transcription()

    def unlink(self):
        compat.check_access(self, 'unlink')
        if any(rec.telnyx_archive_state not in (False, 'removed') for rec in self.sudo()):
            raise UserError('Finish or remove the Google Cloud copy before deleting this recording.')
        return super().unlink()
