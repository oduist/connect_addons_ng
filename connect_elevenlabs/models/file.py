"""Public IVR prompts. Never put customer recordings or transcripts here."""
from odoo.addons.connect.compat import check_access
import base64
import uuid
from datetime import timedelta
from urllib.parse import urljoin

from markupsafe import Markup

from odoo import api, fields, models, release
from odoo.exceptions import ValidationError

from ..api.changes import digest
from ..api.client import MAX_BYTES
from .settings import ADMIN


class ElevenlabsFile(models.Model):
    _name = 'connect.elevenlabs_file'
    _description = 'ElevenLabs IVR prompt'
    _rec_name = 'text'

    text = fields.Char(required=True)
    file = fields.Binary(attachment=True, readonly=True, copy=False)
    filename = fields.Char(readonly=True, copy=False)
    preview_audio = fields.Html(compute='_compute_preview_audio', string='Preview', sanitize=False)
    state = fields.Selection([
        ('queued', 'Queued'), ('sending', 'Submitting'), ('unknown', 'Check provider'),
        ('failed', 'Failed'), ('done', 'Ready'),
    ], readonly=True, index=True, copy=False, groups=ADMIN)
    fingerprint = fields.Char(readonly=True, copy=False, groups=ADMIN)
    problem = fields.Char(readonly=True, copy=False, groups=ADMIN)
    submitted = fields.Datetime(readonly=True, copy=False, groups=ADMIN)

    @api.constrains('text')
    def _regenerate_file(self):
        settings = self.env['connect.settings'].sudo()._elevenlabs_settings()
        for rec in self.sudo():
            if rec.state in ('sending', 'unknown'):
                raise ValidationError('Check the existing prompt submission first.')
            if not settings.elevenlabs_enabled:
                continue
            try:
                fingerprint = digest([rec.text, settings._prompt_options()])
            except ValidationError as exc:
                rec.write({'state': 'failed', 'problem': str(exc), 'file': False, 'filename': False})
                continue
            if rec.fingerprint == fingerprint and (rec.file or rec.state == 'queued'):
                continue
            rec.write({'state': 'queued', 'fingerprint': fingerprint, 'problem': False,
                       'file': False, 'filename': False})

    def action_retry(self):
        self.env['connect.settings']._check_elevenlabs_admin()
        self.ensure_one()
        check_access(self, 'write')
        self.env.cr.execute('SELECT id FROM connect_elevenlabs_file WHERE id = %s FOR UPDATE', (self.id,))
        self.invalidate_recordset()
        if self.state not in ('unknown', 'failed'):
            raise ValidationError('Only a failed or reconciled submission can be requeued.')
        if not self.env['connect.settings'].sudo().get_param('elevenlabs_enabled'):
            raise ValidationError('Enable ElevenLabs first.')
        self.write({'state': False})
        self._regenerate_file()

    def _synthesize(self, settings, options):
        self.ensure_one()
        try:
            client = settings.get_elevenlabs_client()
            chunks = client.text_to_speech.stream(text=self.text, request_options={'max_retries': 0}, **options)
            audio = bytearray()
            for chunk in chunks:
                if len(audio) + len(chunk) > MAX_BYTES:
                    raise ValueError('Prompt audio exceeds the storage limit.')
                audio.extend(chunk)
            if not audio:
                raise ValueError('Empty prompt.')
        except Exception as exc:
            status = getattr(exc, 'status_code', None)
            rejected = isinstance(status, int) and 400 <= status < 500 and status != 408
            self.write({'state': 'failed' if rejected else 'unknown',
                        'problem': 'Prompt submission failed (%s).' % type(exc).__name__})
            return
        self.write({'file': base64.b64encode(audio), 'filename': uuid.uuid4().hex + '.mp3',
                    'state': 'done', 'problem': False})
        attachment = self.env['ir.attachment'].search([
            ('res_model', '=', self._name), ('res_field', '=', 'file'), ('res_id', '=', self.id),
        ], limit=1)
        if attachment:
            attachment.mimetype = 'audio/mpeg'

    @api.model
    def _cron_prompts(self, limit=8):
        settings = self.env['connect.settings'].sudo()._elevenlabs_settings()
        self.sudo().search([
            ('state', '=', 'sending'), ('submitted', '<', fields.Datetime.now() - timedelta(minutes=10)),
        ]).write({'state': 'unknown', 'problem': 'Interrupted. Check speech history.'})
        if not settings.elevenlabs_enabled:
            return
        for _ in range(limit):
            self.flush_model(['state'])
            self.env.cr.execute("""
                SELECT id FROM connect_elevenlabs_file WHERE state = 'queued'
                ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED
            """)
            row = self.env.cr.fetchone()
            if not row:
                break
            rec = self.sudo().browse(row[0])
            try:
                options = settings._prompt_options()
                settings._elevenlabs_key()
                if digest([rec.text, options]) != rec.fingerprint:
                    raise ValidationError('Voice settings have changed. Queue the current prompts again.')
            except ValidationError as exc:
                rec.write({'state': 'failed', 'problem': str(exc)})
                continue
            rec.write({'state': 'sending', 'submitted': fields.Datetime.now()})
            if self.env.context.get('cron_id'):
                self.env.cr.commit()
            rec._synthesize(settings, options)
            if self.env.context.get('cron_id'):
                if release.version_info[0] >= 19:
                    if not self.env['ir.cron']._commit_progress(1):
                        break
                else:
                    self.env.cr.commit()

    def get_file_path(self):
        self.ensure_one()
        return '/web/content/connect.elevenlabs_file/{}/file/{}'.format(self.id, self.filename)

    def get_file_url(self):
        return urljoin(self.env['connect.settings'].sudo().get_param('api_url'), self.get_file_path())

    @api.depends('filename')
    def _compute_preview_audio(self):
        for rec in self:
            rec.preview_audio = (Markup('<audio preload="none" controls="controls"><source src="%s"/></audio>')
                                 % rec.get_file_path()) if rec.filename else False
