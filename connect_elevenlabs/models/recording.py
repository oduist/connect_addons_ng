# -*- coding: utf-8 -*-
import io
import logging

from odoo import api, fields, models, release

logger = logging.getLogger(__name__)


class Recording(models.Model):
    _inherit = 'connect.recording'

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
                rec.list_summary = rec.elevenlabs_summary
            else:
                rec.list_summary = rec.summary or ''

    def _get_list_view_summary(self):
        for rec in self:
            if rec.elevenlabs_summary:
                rec.list_view_summary = rec.elevenlabs_summary
            else:
                rec.list_view_summary = rec.summary

    def transcribe_recording(self, openai_api_key, summary_prompt):
        self._check_transcription_access()
        settings = self.env['connect.settings'].sudo()
        if (settings.get_param('transcript_provider') != 'elevenlabs'
                or not settings.get_param('elevenlabs_enabled')
                or not self.env['oduist.license'].check_license('connect_elevenlabs', silent=True)):
            return super().transcribe_recording(openai_api_key, summary_prompt)
        result = {'transcription_error': False, 'transcription_pending': False}
        try:
            client = settings.get_elevenlabs_client()
            with io.BytesIO() as audio_file:
                self._fetch_media_to(audio_file)
                audio_file.seek(0)
                response = client.speech_to_text.convert(
                    file=audio_file,
                    model_id="scribe_v1",  # Model to use, for now only "scribe_v1" is supported
                    diarize=True,  # Whether to annotate who is speaking
                    tag_audio_events=False,  # Tag audio events like laughter, applause, etc.
                )
            result['transcript'] = response.text or ''
            if self._is_summarizable(result['transcript']):
                result.update(self.make_summary(
                    settings.get_openai_client(), summary_prompt, result['transcript']))
        except Exception as e:
            logger.exception('ElevenLabs transcription failed')
            result['transcription_error'] = str(e)
        self.write(result)
        self._delete_after_successful_transcription()
