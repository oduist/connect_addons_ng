import re

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from .settings import ADMIN

SCRIBE = [
    ('scribe_v2', 'Scribe v2'),
    ('scribe_v3', 'Scribe v3'),
    ('scribe_v2_medical', 'Scribe v2 Medical'),
    ('scribe_v1', 'Scribe v1 (legacy)'),
]


class SpeechSettings(models.Model):
    _inherit = 'connect.settings'

    elevenlabs_stt_model = fields.Selection(SCRIBE, string='Speech recognition', default='scribe_v2', groups=ADMIN)
    elevenlabs_language = fields.Char(string='Spoken language', groups=ADMIN,
                                      help='Optional ISO 639-1 or 639-3 code. Leave empty for automatic detection.')
    elevenlabs_secondary_languages = fields.Char(string='Additional languages', groups=ADMIN,
                                                  help='Comma-separated language codes for Scribe v3.')
    elevenlabs_diarize = fields.Boolean(string='Identify speakers', default=True, groups=ADMIN)
    elevenlabs_speakers = fields.Integer(string='Maximum speakers', groups=ADMIN, help='0 for automatic detection.')
    elevenlabs_timestamps = fields.Selection([
        ('none', 'None'), ('word', 'Word'), ('character', 'Character'),
    ], default='word', string='Time codes', groups=ADMIN)
    elevenlabs_tag_events = fields.Boolean(string='Include sound events', groups=ADMIN)
    elevenlabs_no_verbatim = fields.Boolean(string='Omit filler words', groups=ADMIN)
    elevenlabs_keyterms = fields.Text(string='Key terms', groups=ADMIN,
                                     help='One term per line. ElevenLabs charges extra for this option.')
    elevenlabs_tts_model = fields.Many2one('connect.elevenlabs_model', groups=ADMIN, ondelete='restrict',
                                          string='Prompt synthesis', help='Defaults to Eleven Multilingual v2.')
    elevenlabs_tts_language = fields.Char(string='Prompt language', groups=ADMIN,
                                         help='Optional ISO 639-1 language code for compatible models.')
    elevenlabs_tts_dictionaries = fields.Many2many(
        'connect.elevenlabs_model', 'connect_elevenlabs_settings_dict_rel', 'settings_id', 'dictionary_id',
        string='Prompt dictionaries', groups=ADMIN)

    @api.constrains('elevenlabs_language', 'elevenlabs_secondary_languages', 'elevenlabs_stt_model',
                    'elevenlabs_diarize', 'elevenlabs_speakers', 'elevenlabs_keyterms', 'elevenlabs_no_verbatim')
    def _check_scribe(self):
        for rec in self.sudo():
            rec._scribe_options()

    def _scribe_options(self):
        self.ensure_one()
        model = self.elevenlabs_stt_model or 'scribe_v2'
        options = {
            'model_id': model, 'diarize': self.elevenlabs_diarize,
            'tag_audio_events': self.elevenlabs_tag_events,
            'timestamps_granularity': self.elevenlabs_timestamps or 'word',
        }
        language = (self.elevenlabs_language or '').strip().lower()
        extra = [v.strip().lower() for v in (self.elevenlabs_secondary_languages or '').split(',') if v.strip()]
        if any(not re.fullmatch('[a-z]{2,3}', v) for v in ([language] if language else []) + extra):
            raise ValidationError('Use two- or three-letter ISO language codes.')
        if language:
            options['language_code'] = language
        if extra:
            if model != 'scribe_v3' or not language:
                raise ValidationError('Additional languages require Scribe v3 and a primary language.')
            options['secondary_language_codes'] = list(dict.fromkeys(extra))
        speakers = self.elevenlabs_speakers
        if not 0 <= speakers <= 32:
            raise ValidationError('Maximum speakers must be between 0 and 32.')
        if speakers and self.elevenlabs_diarize:
            options['num_speakers'] = speakers
        if self.elevenlabs_no_verbatim:
            options['no_verbatim'] = True
        terms = list(dict.fromkeys(v.strip() for v in (self.elevenlabs_keyterms or '').splitlines() if v.strip()))
        if terms:
            if len(terms) > 1000 or any(
                    len(v) > 50 or len(v.split()) > 5 or set(v) & set('<>{}[]\\') for v in terms):
                raise ValidationError('Use up to 1000 key terms of at most 50 characters and five words each. '
                                      'Remove brackets, braces and backslashes.')
            options['keyterms'] = terms
        if model == 'scribe_v1' and (terms or self.elevenlabs_no_verbatim):
            raise ValidationError('Select Scribe v2 or v3 for key terms or filler word removal.')
        return options

    def _prompt_options(self):
        self.ensure_one()
        voice, model = self.elevenlabs_voice, self.elevenlabs_tts_model
        if not voice.voice_id or not voice.available:
            raise ValidationError('Select an available ElevenLabs voice for prompts.')
        if model and (model.kind != 'tts' or not model.available or model.deprecated):
            raise ValidationError('Select an available speech synthesis model.')
        uid = model.remote_id or 'eleven_multilingual_v2'
        options = {'voice_id': voice.voice_id, 'model_id': uid, 'output_format': 'mp3_44100_128'}
        if self.elevenlabs_tts_language:
            code = self.elevenlabs_tts_language.lower().strip()
            if uid == 'eleven_multilingual_v2' or not re.fullmatch('[a-z]{2}', code) or (
                    model.languages and code not in {v.strip() for v in model.languages.split(',')}):
                raise ValidationError('This model cannot enforce the selected prompt language.')
            options['language_code'] = code
        if len(self.elevenlabs_tts_dictionaries) > 3:
            raise ValidationError('Select at most three pronunciation dictionaries.')
        if self.elevenlabs_tts_dictionaries:
            options['pronunciation_dictionary_locators'] = self.elevenlabs_tts_dictionaries.sorted('id')._locators()
        return options
