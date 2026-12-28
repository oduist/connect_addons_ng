# -*- coding: utf-8 -*-
from odoo.addons.connect import compat
from datetime import timedelta
from tempfile import SpooledTemporaryFile

from psycopg2 import DatabaseError
from psycopg2.extensions import TransactionRollbackError

from odoo import api, fields, models, release
from odoo.exceptions import ValidationError
from odoo.tools import plaintext2html

from .settings import ADMIN, in_cron

# Only calls made from our cron override carry this in-process marker.
_CRON = object()


class Recording(models.Model):
    _inherit = 'connect.recording'

    elevenlabs_stt_state = fields.Selection([
        ('queued', 'Queued'), ('sending', 'Submitting'), ('unknown', 'Check provider'),
        ('failed', 'Failed'), ('done', 'Transcribed'),
    ], readonly=True, copy=False, index=True, string='Speech recognition')
    elevenlabs_stt_id = fields.Char(copy=False, string='ElevenLabs transcript ID', groups=ADMIN)
    elevenlabs_stt_started = fields.Datetime(copy=False, readonly=True, groups=ADMIN)
    elevenlabs_stt_used = fields.Char(copy=False, readonly=True, string='Scribe model')
    elevenlabs_stt_language = fields.Char(copy=False, readonly=True, string='Detected language')
    elevenlabs_stt_words = compat.Json(copy=False, readonly=True, groups=ADMIN, string='Speakers and time codes')
    elevenlabs_transcript = fields.Text(readonly=True)
    elevenlabs_summary = fields.Text(readonly=True)
    elevenlabs_media_file = fields.Binary()
    list_summary = fields.Html(compute='_compute_list_summary', string='List Summary')
    if release.version_info[0] >= 17.0:
        elevenlabs_recording_widget = fields.Html(compute='_elevenlabs_recording_widget',
                                                  sanitize=False)
    else:
        elevenlabs_recording_widget = fields.Char(compute='_elevenlabs_recording_widget')

    def _elevenlabs_recording_widget(self):
        for rec in self:
            if not rec.elevenlabs_media_file:
                rec.elevenlabs_recording_widget = ''
                continue
            rec.elevenlabs_recording_widget = '<audio id="sound_file" preload="auto" ' \
                'controls="controls"> ' \
                '<source src="/web/content?model=connect.recording&' \
                'id={recording_id}&filename={filename}&field={source}&' \
                'filename_field=recording_filename&download=True" />' \
                '</audio>'.format(
                    recording_id=rec.id,
                    filename='elevenlabs_recording.mp3',
                    source='elevenlabs_media_file')

    @api.depends('summary', 'elevenlabs_summary')
    def _compute_list_summary(self):
        """Compute list_summary by prioritizing elevenlabs_summary over summary"""
        for rec in self:
            if rec.elevenlabs_summary:
                # The provider returns plain text and this is an HTML field.
                rec.list_summary = plaintext2html(rec.elevenlabs_summary)
            else:
                rec.list_summary = rec.summary or ''

    def _get_list_view_summary(self):
        for rec in self:
            if rec.elevenlabs_summary:
                rec.list_view_summary = plaintext2html(rec.elevenlabs_summary)
            else:
                rec.list_view_summary = rec.summary

    @api.model
    def _cron_transcribe_recordings(self, limit=20):
        self.sudo().search([
            ('elevenlabs_stt_state', '=', 'sending'),
            ('elevenlabs_stt_started', '<', fields.Datetime.now() - timedelta(minutes=10)),
        ]).write({'elevenlabs_stt_state': 'unknown', 'transcription_pending': False,
                  'transcription_error': 'Submission interrupted. Check the ElevenLabs transcript history.'})
        # Another source can supply the transcript while the request is queued.
        self.sudo().search([
            ('elevenlabs_stt_state', '=', 'queued'), ('transcript', '!=', False),
        ]).write({'elevenlabs_stt_state': False})
        worker = self.with_context(_elevenlabs_worker=_CRON)
        return super(Recording, worker)._cron_transcribe_recordings(limit=limit)

    def _scribe_enabled(self):
        settings = self.env['connect.settings'].sudo()
        return (settings.get_param('transcript_provider') == 'elevenlabs'
                and settings.get_param('elevenlabs_enabled') and not self._summary_only())

    def _lock_scribe(self):
        self.ensure_one()
        self.flush()
        self.env.cr.execute('SELECT id FROM connect_recording WHERE id = %s FOR UPDATE', (self.id,))
        compat.invalidate_recordset(self)

    def get_transcript(self, fail_silently=False):
        self._check_transcription_access()
        if self.elevenlabs_stt_state in ('sending', 'unknown'):
            if fail_silently:
                return False
            raise ValidationError('Check the existing ElevenLabs submission before continuing.')
        if not self._scribe_enabled():
            if self.elevenlabs_stt_state == 'queued':
                self.sudo().write({'elevenlabs_stt_state': 'failed', 'transcription_pending': False,
                                   'transcription_error': 'The speech recognition provider has changed.'})
                return False
            return super().get_transcript(fail_silently=fail_silently)
        if self.env.context.get('_elevenlabs_worker') is not _CRON and not self.transcript:
            if not self._has_transcription_media():
                if fail_silently:
                    return False
                raise ValidationError('Recording is not available yet!')
            self._lock_scribe()
            if not self.transcript and self.elevenlabs_stt_state not in ('sending', 'unknown', 'done'):
                self.sudo().write({'elevenlabs_stt_state': 'queued', 'transcription_pending': True,
                                   'transcription_error': False})
            return
        settings = self.env['connect.settings'].sudo()
        pbx = self.call.answered_pbx_user or self.call.caller_pbx_user
        prompt = pbx.summary_prompt or settings.get_param('summary_prompt')
        return self.transcribe_recording(settings.get_param('openai_api_key'), prompt)

    def _store_scribe(self, response):
        text = response.text or ''
        if not text.strip():
            raise ValidationError('No speech detected.')
        words = []
        for word in getattr(response, 'words', None) or []:
            item = {key: getattr(word, key, None) for key in ('text', 'type', 'start', 'end', 'speaker_id')}
            if getattr(word, 'characters', None):
                item['characters'] = [{'text': c.text, 'start': c.start, 'end': c.end} for c in word.characters]
            words.append(item)
        self.sudo().write({
            'transcript': text, 'transcription_pending': False, 'transcription_error': False,
            'elevenlabs_stt_state': 'done', 'elevenlabs_stt_words': words or False,
            'elevenlabs_stt_language': getattr(response, 'language_code', None),
            'elevenlabs_stt_id': getattr(response, 'transcription_id', None) or self.sudo().elevenlabs_stt_id,
        })

    def _scribe_summary(self, openai_api_key, summary_prompt):
        if openai_api_key and not self.summary and self._is_summarizable(self.transcript):
            try:
                result = self.make_summary(self.env['connect.settings'].get_openai_client(),
                                           summary_prompt, self.transcript)
            except Exception as error:
                result = {'transcription_error': self._analysis_error('Summary', error)}
            result.setdefault('transcription_error', False)
            self.write(result)
        self._delete_after_successful_transcription()

    def transcribe_recording(self, openai_api_key, summary_prompt):
        self._check_transcription_access()
        if not self._scribe_enabled():
            return super().transcribe_recording(openai_api_key, summary_prompt)
        self._lock_scribe()
        if self.elevenlabs_stt_state in ('sending', 'unknown'):
            return False
        if self.transcript or self.elevenlabs_stt_state == 'done':
            return self._scribe_summary(openai_api_key, summary_prompt)
        submitted = False
        try:
            settings = self.env['connect.settings'].sudo()._elevenlabs_settings()
            options = settings._scribe_options()
            client = settings.get_elevenlabs_client()
            with SpooledTemporaryFile(max_size=4 * 1024 * 1024) as media:
                self.with_context(bin_size=False)._fetch_media_to(media)
                if not media.tell():
                    raise ValidationError('Empty recording.')
                media.seek(0)
                self.sudo().write({
                    'elevenlabs_stt_state': 'sending', 'elevenlabs_stt_started': fields.Datetime.now(),
                    'elevenlabs_stt_used': options['model_id'], 'transcription_pending': False,
                })
                # A crash while the request is in flight must leave a durable claim.
                if self.env.context.get('_elevenlabs_worker') is _CRON and in_cron(self.env):
                    self.env.cr.commit()
                submitted = True
                response = client.speech_to_text.convert(
                    file=media, request_options={'max_retries': 0}, **options)
        except DatabaseError:
            # The transaction is aborted. The worker rolls back and retries conflicts.
            raise
        except Exception as error:
            status = getattr(error, 'status_code', None)
            uncertain = submitted and not (isinstance(status, int) and 400 <= status < 500 and status != 408)
            self.sudo().write({
                'transcription_pending': False, 'elevenlabs_stt_state': 'unknown' if uncertain else 'failed',
                'transcription_error': self._analysis_error('ElevenLabs submission' if submitted else 'Recording', error),
            })
            return False
        if not (getattr(response, 'text', '') or '').strip():
            self.sudo().write({
                'elevenlabs_stt_state': 'unknown', 'elevenlabs_stt_id': getattr(response, 'transcription_id', None),
                'transcription_error': 'No transcript text returned. Check ElevenLabs before retrying.',
            })
            return False
        self._store_scribe(response)
        if self.env.context.get('_elevenlabs_worker') is _CRON and in_cron(self.env):
            # A webhook can update the call during the summary request. The conflict must not
            # discard a transcript that is already paid for.
            self.env.cr.commit()
            try:
                self._scribe_summary(openai_api_key, summary_prompt)
                self.env.cr.flush()
                return
            except TransactionRollbackError:
                # The queue no longer selects this recording. Repeat the summary here once.
                self.env.cr.rollback()
        self._scribe_summary(openai_api_key, summary_prompt)

    def action_recover_scribe(self):
        self.env['connect.settings']._check_elevenlabs_admin()
        self._check_transcription_access()
        self._lock_scribe()
        if self.elevenlabs_stt_state != 'unknown' or not self.elevenlabs_stt_id or self.transcript:
            raise ValidationError('Enter the provider ID for this unresolved recording.')
        client = self.env['connect.settings'].get_elevenlabs_client()
        try:
            response = client.speech_to_text.transcripts.get(self.elevenlabs_stt_id)
        except Exception:
            raise ValidationError('Unable to retrieve this transcript from ElevenLabs.') from None
        if not getattr(response, 'text', None):
            raise ValidationError('No single-channel transcript is available yet.')
        self._store_scribe(response)

    def action_clear_scribe(self):
        self.env['connect.settings']._check_elevenlabs_admin()
        self._check_transcription_access()
        self._lock_scribe()
        if self.elevenlabs_stt_state != 'unknown':
            raise ValidationError('Only unresolved submissions can be cleared.')
        self.write({'elevenlabs_stt_state': False, 'elevenlabs_stt_id': False, 'transcription_error': False})
