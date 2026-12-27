"""Policy for Twilio audio shared by calls, rooms, voicemail and transcription."""

import re
from urllib.parse import urlsplit

from odoo.addons.connect.compat import check_access
from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .recording import recording_location
from .twilio_api import account_sid, region, reload_form, require_admin, revision, valid_sid

ADMIN = 'connect.group_admin'
BLOCKED = ('review', 'encrypted', 'unavailable', 'deleted')
TRACKS = [('both', 'Both sides'), ('inbound', 'Inbound to Twilio'), ('outbound', 'Outbound from Twilio')]


class Settings(models.Model):
    _inherit = 'connect.settings'

    twilio_recording_track = fields.Selection(TRACKS, 'Track for new REST recordings', default='both', groups=ADMIN)
    twilio_recording_mono = fields.Boolean('Mix both sides into one channel', groups=ADMIN)
    twilio_require_redaction = fields.Boolean('Hold new recordings for redaction review', groups=ADMIN)
    twilio_delete_recordings = fields.Boolean('Allow call recording removal on Twilio', groups=ADMIN)
    twilio_delete_audio_results = fields.Boolean('Allow transcription and add-on removal on Twilio', groups=ADMIN)

    def _twilio_explicit_capture(self):
        track = self.get_param('twilio_recording_track') or 'both'
        mono = self.get_param('twilio_recording_mono') or track != 'both'
        return {
            'recording_channels': 'mono' if mono else 'dual',
            'recording_track': track,
            'recording_status_callback_event': ['completed', 'absent'],
        }


class Call(models.Model):
    _inherit = 'connect.call'

    twilio_voicemail_sid = fields.Char('Twilio voicemail SID', groups=ADMIN, readonly=True, copy=False)


    def _get_recording_data(self):
        super()._get_recording_data()
        for call in self:
            if call.recording.twilio_voicemail or call.recording.twilio_audio_state == 'unavailable':
                # The voicemail player already presents its own clip. A later
                # leg without audio must not hide an earlier recording.
                # Search under the user's rules. The one2many cache is shared with
                # sudo and may hold recordings of other participants.
                rows = self.env['connect.recording'].search(
                    [('call', 'in', call.ids), ('twilio_voicemail', '=', False)], order='id')
                audio = (rows.filtered(lambda row: row.twilio_audio_state != 'unavailable') or rows)[-1:]
                call.recording = audio
                call.recording_icon = '<span class="fa fa-file-sound-o"/>' if audio else ''
                call.recording_widget = audio.recording_widget if audio else ''


class Recording(models.Model):
    _inherit = 'connect.recording'

    twilio_audio_region = fields.Char('Region', readonly=True, copy=False, groups=ADMIN)
    twilio_audio_state = fields.Selection([
        ('available', 'Available'), ('review', 'Redaction review required'),
        ('redacted', 'Redaction verified'), ('encrypted', 'Encrypted on Twilio'),
        ('unavailable', 'Unavailable'), ('deleted', 'Removed from Twilio'),
    ], 'Audio', readonly=True, copy=False, index=True)
    twilio_audio_channels = fields.Integer('Audio channels', readonly=True, copy=False)
    twilio_audio_error = fields.Char('Recording error code', readonly=True, copy=False)
    twilio_audio_key = fields.Char('Encryption key SID', readonly=True, copy=False, groups=ADMIN)
    twilio_audio_deleted = fields.Datetime('Removed on Twilio', readonly=True, copy=False, groups=ADMIN)
    twilio_voicemail = fields.Boolean('Voicemail', readonly=True, copy=False)
    twilio_review_required = fields.Boolean('Redaction required', readonly=True, copy=False, groups=ADMIN)
    twilio_review_reference = fields.Char('Evidence reference', copy=False, groups=ADMIN)
    twilio_reviewed_at = fields.Datetime('Reviewed at', readonly=True, copy=False, groups=ADMIN)
    twilio_reviewer = fields.Many2one('res.users', 'Reviewed by', readonly=True, copy=False, groups=ADMIN)
    twilio_review_digest = fields.Char(readonly=True, copy=False, groups=ADMIN)

    twilio_can_remove_audio = fields.Boolean(compute='_compute_audio_permissions', groups=ADMIN)
    twilio_can_remove_result = fields.Boolean(compute='_compute_audio_permissions', groups=ADMIN)
    twilio_audio_cost = fields.Char('Recording cost', compute='_compute_audio_cost', groups=ADMIN)

    def _compute_audio_permissions(self):
        settings = self.env['connect.settings']
        self.twilio_can_remove_audio = bool(settings.get_param('twilio_delete_recordings'))
        self.twilio_can_remove_result = bool(settings.get_param('twilio_delete_audio_results'))

    @api.depends('price', 'price_unit')
    def _compute_audio_cost(self):
        for rec in self:
            rec.twilio_audio_cost = ('%s %s' % (rec.price, rec.price_unit)).strip() if rec.price and rec.price_unit else False

    def _twilio_audio_guard(self):
        """Check rights and ownership before accessing a specific remote object."""
        self.ensure_one()
        require_admin(self)
        check_access(self.call, 'read')
        if (not self.call or not self.channel or self.channel.call != self.call
                or self.call_sid != self.channel.sid or not valid_sid(self.call_sid, 'CA')
                or not valid_sid(self.sid, 'RE') or self.twilio_account_sid != account_sid(self.env)
                or self.channel.twilio_account_sid and self.channel.twilio_account_sid != self.twilio_account_sid
                or self.twilio_audio_region and self.twilio_audio_region != region(self.env)
                or self.company_id and self.company_id not in self.env.companies):
            raise AccessError('Select a recording of this call, account, company and region.')
        self.env.cr.execute('SELECT id FROM connect_recording WHERE id = %s FOR UPDATE', [self.id])
        if self.twilio_audio_deleted:
            raise UserError('This recording was removed from Twilio.')
        return self.env['connect.settings'].get_client()

    def _twilio_audio_values(self, row, *, approve=False):
        """An empty recordset denotes first ingestion. Never retain a withheld location."""
        old = self
        selected = region(self.env)
        if old:
            old.ensure_one()
            if old.twilio_audio_deleted or (old.twilio_audio_region and old.twilio_audio_region != selected):
                raise UserError('This recording was removed or belongs to a different region.')
        required = (old.twilio_review_required if old and old.twilio_audio_state
                    else self.env['connect.settings'].sudo().get_param('twilio_require_redaction'))
        details = getattr(row, 'encryption_details', None)
        # The REST resource prefixes the names used in the recording callback.
        key = (details.get('encryption_public_key_sid') or details.get('public_key_sid')
               if isinstance(details, dict) else None)
        channels = str(getattr(row, 'channels', '') or '')
        error = str(getattr(row, 'error_code', '') or '')
        location = recording_location(self.env, row.media_url) if row.status == 'completed' else ''
        digest = revision(row.account_sid, selected, row.sid, row.call_sid, row.conference_sid,
                          row.source, row.duration, row.start_time, channels, location)
        reviewed = old and old.twilio_review_digest == digest and old.twilio_reviewed_at
        if details or old and old.twilio_audio_state == 'encrypted':
            state = 'encrypted'
        elif not location:
            state = 'unavailable'
        elif required:
            state = 'redacted' if approve or reviewed else 'review'
        else:
            state = 'available'
        vals = {
            'twilio_audio_region': selected, 'twilio_audio_state': state,
            'twilio_audio_channels': int(channels) if channels in ('1', '2') else 0,
            'twilio_audio_error': error if re.fullmatch('[0-9]{3,6}', error) else False,
            'twilio_audio_key': key if valid_sid(key, 'CR') else old.twilio_audio_key or False,
            'twilio_review_required': bool(required),
            'media_url': location if state not in BLOCKED else False,
        }
        if state in BLOCKED:
            vals.update(transcription_pending=False, transcription_token=False)
        if approve:
            duration = int(row.duration or 0)
            if (state != 'redacted' or selected != 'us1' or not 0 < duration <= 600
                    or duration != self.duration or self.source != ('Conference' if row.conference_sid else row.source)
                    or not urlsplit(location).netloc.endswith('.twilio.com')):
                raise UserError('Cannot verify masking for this recording. Keep the audio withheld.')
            vals.update(twilio_review_digest=digest, twilio_reviewed_at=fields.Datetime.now(),
                        twilio_reviewer=self.env.uid)
        elif old and old.twilio_review_digest and (not reviewed or state != 'redacted'):
            vals.update(twilio_review_digest=False, twilio_reviewed_at=False, twilio_reviewer=False,
                        twilio_review_reference=False)
        return vals

    def _twilio_save_audio(self, values):
        """Never resurrect a previously removed provider link or replace another voicemail."""
        if self:
            self._twilio_check_binding(values['twilio_account_sid'],
                                       self.env['connect.channel'].browse(values['channel']))
            if self.twilio_audio_deleted:
                return self
            self.write(values)
            local = self
        else:
            local = self.create(values)
        if local.twilio_voicemail:
            call = local.call
            current = self.search([('call', '=', call.id), ('sid', '=', call.twilio_voicemail_sid)], limit=1)
            # An empty clip (absent or failed) gives way to a real message.
            if (call.twilio_voicemail_sid == local.sid or not call.twilio_voicemail_sid
                    or local.status == 'completed' and current.status in ('absent', 'failed')):
                call.write({'twilio_voicemail_sid': local.sid, 'voicemail_url': local.media_url,
                            'voicemail_duration': local.duration})
        return local

    def action_twilio_release_audio(self):
        self._twilio_audio_guard()
        if (self.twilio_audio_state != 'review' or not self.twilio_review_required
                or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 _./-]{4,99}', self.twilio_review_reference or '')):
            raise ValidationError('Enter the internal reference for the redaction check (5 to 100 characters).')
        row = self._twilio_fetch_audio(self.twilio_account_sid, self.sid)
        self._twilio_save_audio(self.prepare_data(row, approve=True))
        return reload_form()

    def _twilio_mark_deleted(self):
        self.ensure_one()
        values = {'twilio_audio_deleted': fields.Datetime.now()}
        if not self._s3_object() and not self.recording_attachment:
            values.update(media_url=False, status='deleted', twilio_audio_state='deleted',
                          transcription_pending=False, transcription_token=False)
            if self.twilio_voicemail and self.call.twilio_voicemail_sid == self.sid:
                self.call.voicemail_url = False
        self.write(values)

    def _auto_transcribe(self):
        if self.twilio_audio_state and self.env['connect.settings'].sudo().get_param('twilio_batch_mode') == 'expect':
            return False
        return self.twilio_audio_state not in BLOCKED and not self.twilio_voicemail and super()._auto_transcribe()

    def _get_media_src(self, proxy_recordings):
        if self.twilio_audio_state in BLOCKED:
            return ''
        return super()._get_media_src(proxy_recordings or self.twilio_audio_state == 'redacted')

    def _get_media_download_url(self):
        if self.twilio_audio_state in BLOCKED:
            return ''
        return super()._get_media_download_url()

    def _fetch_media_to(self, temp_file):
        if self.twilio_audio_state in BLOCKED:
            raise UserError('This recording is unavailable for analysis.')
        return super()._fetch_media_to(temp_file)

    def get_transcript(self, fail_silently=False):
        self.ensure_one()
        # The next provider may handle silent exclusions before its policy
        # check. Intercept only recordings that Twilio itself must withhold.
        if self.twilio_audio_state in BLOCKED:
            self._check_transcription_access()
            if fail_silently:
                return False
            raise UserError('This recording is unavailable for analysis.')
        return super().get_transcript(fail_silently=fail_silently)
