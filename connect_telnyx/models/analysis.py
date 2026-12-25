"""Company-specific analysis and retention for Telnyx conversations."""
from odoo.addons.connect import compat
from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

ADMIN = 'connect.group_admin'
INTERNAL = object()
PROTECTED = {'telnyx_redaction_scope', 'telnyx_intake', 'telnyx_analysis_restricted', 'telnyx_analysis_requested', 'telnyx_media_purged'}


class AnalysisSettings(models.Model):
    _inherit = 'connect.settings'

    telnyx_analysis_mode = fields.Selection([
        ('legacy', 'Use Connect settings'), ('manual', 'Administrator requests only'),
        ('off', 'No OpenAI processing'),
    ], string='Telnyx transcription and summaries', company_dependent=True,
        groups=ADMIN, default='legacy')
    telnyx_private_analysis = fields.Boolean(
        string='Keep results on the recording only', company_dependent=True, groups=ADMIN,
        help='Applies to new recordings, including Telnyx assistant conversations. '
             'Keep transcripts and summaries out of the call and linked discussions.')


class RecordingAnalysis(models.Model):
    _inherit = 'connect.recording'

    telnyx_analysis_restricted = fields.Boolean(readonly=True, copy=False, string='Private results')
    telnyx_media_purged = fields.Boolean(readonly=True, copy=False, string='Audio removed from Odoo')
    telnyx_analysis_requested = fields.Boolean(readonly=True, copy=False, groups=ADMIN)
    telnyx_analysis_state = fields.Selection([
        ('off', 'Processing disabled'), ('pending', 'Queued'), ('waiting', 'Waiting for content'),
        ('transcribe', 'Ready to transcribe'), ('summarize', 'Ready to summarize'),
        ('retry', 'Processing failed'), ('done', 'Complete'),
    ], compute='_compute_telnyx_analysis_state', groups=ADMIN, string='Analysis')

    def _telnyx_analysis(self):
        self.ensure_one()
        return bool(self.telnyx_recording_id or self.source == 'telnyx-ai')

    def _telnyx_analysis_mode(self):
        self.ensure_one()
        if self.telnyx_redaction_scope:
            return 'off'
        settings = self.env['connect.settings'].sudo().with_company(self.company_id or self.env.company)
        if settings._telnyx_binding_state() in ('disabled', 'moved'):
            return 'off'
        return settings.get_param('telnyx_analysis_mode') or 'legacy'

    @api.model_create_multi
    def create(self, vals_list):
        # The core constraint can publish an assistant transcript during
        # create itself. Take the snapshot before that first INSERT.
        prepared = []
        for vals in vals_list:
            if PROTECTED.intersection(vals):
                raise AccessError('Analysis controls are set by the recording service.')
            if vals.get('telnyx_recording_id') or vals.get('source') == 'telnyx-ai':
                company = self.env.company
                for field in ('call', 'channel', 'partner', 'called_user'):
                    if vals.get(field):
                        parent = self.env[self._fields[field].comodel_name].sudo().browse(vals[field])
                        if parent.company_id:
                            company = parent.company_id
                            break
                private = self.env['connect.settings'].sudo().with_company(company).get_param(
                    'telnyx_private_analysis')
                call = self.env['connect.call'].sudo().browse(vals.get('call') or [])
                scope = call._redaction_scope()
                leg = self.env['connect.channel'].sudo().browse(vals.get('channel') or [])
                if leg.telnyx_capture_policy == 'user' and not call.telnyx_ai_redaction:
                    scope = (leg.telnyx_capture_scopes or {}).get(vals.get('telnyx_recording_id'), scope)
                if not scope and not leg.telnyx_capture_policy and vals.get('source') != 'telnyx-ai':
                    scope = self.env['connect.settings']._redaction()
                if scope:
                    vals = dict(vals, transcript=False, summary=False, transcription_pending=False,
                                transcription_error=False, recording_attachment=False, recording_filename=False,
                                media_url=False)
                vals = dict(vals, telnyx_analysis_restricted=bool(private or scope), telnyx_redaction_scope=scope,
                            telnyx_analysis_requested=False, telnyx_media_purged=False)
            prepared.append(vals)
        return super().create(prepared)

    def write(self, vals):
        if PROTECTED.intersection(vals) and self.env.context.get('telnyx_analysis_internal') is not INTERNAL:
            raise AccessError('Analysis controls are set by the recording service.')
        if (any(vals.get(key) for key in ('transcript', 'summary', 'transcription_pending', 'telnyx_intake',
                                          'recording_attachment', 'transcription_error'))
                and self.filtered('telnyx_redaction_scope')):
            raise AccessError('Protected recordings cannot store original audio, transcripts or summaries.')
        if 'transcription_pending' in vals and not vals['transcription_pending']:
            # Consume a manual authorization even when execution was cancelled.
            if any(self.sudo().mapped('telnyx_analysis_requested')):
                vals = dict(vals, telnyx_analysis_requested=False)
        return super().write(vals)

    def copy(self, default=None):
        if self.filtered('telnyx_analysis_restricted'):
            raise UserError('A recording with private results cannot be duplicated.')
        return super().copy(default)

    def _shareable_analysis(self):
        return super()._shareable_analysis().filtered(lambda rec: not rec.telnyx_analysis_restricted)

    def _auto_transcribe(self):
        if self._telnyx_analysis():
            return (not self._uses_provider_transcript() and self._telnyx_analysis_mode() == 'legacy'
                    and super()._auto_transcribe())
        return super()._auto_transcribe()

    def _summary_only(self):
        return (self._telnyx_analysis() and bool(self.transcript)) or super()._summary_only()

    @api.depends('transcript', 'summary', 'transcription_pending', 'transcription_error',
                 'source', 'telnyx_recording_id', 'company_id', 'media_url', 'recording_attachment')
    def _compute_telnyx_analysis_state(self):
        for rec in self:
            state = False
            if rec._telnyx_analysis():
                if rec.summary or (rec.transcript and not rec._is_summarizable(rec.transcript)):
                    state = 'done'
                elif rec._telnyx_analysis_mode() == 'off':
                    state = 'off'
                elif rec.transcription_pending:
                    state = 'pending'
                elif not rec.transcript and (rec._uses_provider_transcript()
                                             or not (rec.media_url or rec.recording_attachment)):
                    state = 'waiting'
                elif rec.transcription_error:
                    state = 'retry'
                else:
                    state = 'summarize' if rec.transcript else 'transcribe'
            rec.telnyx_analysis_state = state

    def action_telnyx_request_analysis(self):
        self.ensure_one()
        compat.check_access(self, 'write')
        if not (self.env.su or self.env.user.has_group(ADMIN)):
            raise AccessError('Only a Connect administrator can request analysis.')
        if (not self._telnyx_analysis() or self._telnyx_analysis_mode() == 'off'
                or self.telnyx_analysis_state not in ('transcribe', 'summarize', 'retry')):
            raise UserError('This recording is not available for a new analysis request.')
        if not self.env['connect.settings'].sudo().get_param('openai_api_key'):
            raise UserError('Configure the OpenAI API key in Connect first.')
        self.with_context(telnyx_analysis_internal=INTERNAL).write({
            'telnyx_analysis_requested': True, 'transcription_pending': True,
            'transcription_error': False,
        })
        return True

    def _telnyx_analysis_allowed(self):
        mode = self._telnyx_analysis_mode()
        return mode == 'legacy' or (mode == 'manual' and self.transcription_pending
                                    and self.sudo().telnyx_analysis_requested)

    def _check_transcription_access(self):
        super()._check_transcription_access()
        if self._telnyx_analysis() and not self._telnyx_analysis_allowed():
            raise UserError('Company policy does not allow this transcription request.')

    def get_transcript(self, fail_silently=False):
        self.ensure_one()
        compat.check_access(self, 'write')
        if not self._telnyx_analysis():
            return super().get_transcript(fail_silently=fail_silently)
        if fail_silently and not self._telnyx_analysis_allowed():
            return False
        summary_only = self._summary_only()
        result = super().get_transcript(fail_silently=fail_silently)
        if (summary_only and result is not False and self.summary
                and (self.telnyx_analysis_restricted or not self._uses_provider_transcript())):
            self._delete_after_successful_transcription()
        return result

    def transcribe_recording(self, openai_api_key, summary_prompt):
        self._check_transcription_access()
        if self._telnyx_analysis() and self._summary_only():
            raise UserError('Use the available transcript to request a summary.')
        return super().transcribe_recording(openai_api_key, summary_prompt)

    def _remove_processed_audio(self):
        if not self.telnyx_analysis_restricted and not self.sudo().telnyx_callback_key:
            return super()._remove_processed_audio()
        # Retain the callback key even for public transcripts. Otherwise a
        # completed retry recreates the audio and can bill for another analysis.
        self._sync_analysis_to_call()
        self.with_context(telnyx_analysis_internal=INTERNAL).write({
            'media_url': False, 'recording_attachment': False,
            'recording_filename': False, 'telnyx_media_purged': True,
        })
        return True
