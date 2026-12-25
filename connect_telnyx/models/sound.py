"""Reusable, validated audio for TeXML Play."""
from odoo import _ as translate
from odoo.addons.connect.compat import check_access
import base64
import hashlib
import io
import time
import wave

from odoo import api, fields, models, tools
from odoo.exceptions import AccessError, ValidationError

from .utils import callback_url
from .settings import MAX_VOICE_SAMPLE_CHARS, TELNYX_SYSTEM_VOICE_DEFAULT

MAX_BYTES = 10 * 1024 * 1024
MEDIA_LIFETIME = 900


def validate_audio(encoded, speech):
    if not encoded or len(encoded) > 4 * ((MAX_BYTES + 2) // 3):
        raise ValidationError('Choose an audio file up to 10 MiB.')
    try:
        data = base64.b64decode(encoded, validate=True)
        if len(data) > MAX_BYTES:
            raise ValueError()
        if speech and (data.startswith(b'ID3') or data[:2] in (b'\xff\xfb', b'\xff\xf3', b'\xff\xf2')):
            return 'mp3', hashlib.sha256(data).hexdigest()
        with wave.open(io.BytesIO(data), 'rb') as wav:
            size = wav.getsampwidth() * wav.getnchannels()
            frames = wav.getnframes()
            if (wav.getsampwidth() != 2 or wav.getnchannels() not in (1, 2)
                    or not 8000 <= wav.getframerate() <= 48000 or not frames
                    or len(wav.readframes(frames)) != frames * size):
                raise ValueError()
    except (ValueError, EOFError, wave.Error, OverflowError) as exc:
        raise ValidationError(
            'Use a complete 16-bit PCM WAV file, mono or stereo, 8 to 48 kHz, up to 10 MiB.'
        ) from exc
    return 'wav', hashlib.sha256(data).hexdigest()


class Sound(models.Model):
    _name = 'connect.telnyx.sound'
    _description = 'Telnyx Sound'
    _order = 'name, id'

    name = fields.Char(required=True)
    source = fields.Selection([('wav', 'WAV upload'), ('tts', 'Text to speech')],
                              required=True, default='wav')
    text = fields.Text(string='Speech Text')
    voice = fields.Char(default=lambda self: self.env['connect.settings'].sudo().get_param(
        'telnyx_system_voice', TELNYX_SYSTEM_VOICE_DEFAULT))
    audio = fields.Binary(attachment=True)
    filename = fields.Char()
    wav_seconds = fields.Float(compute='_compute_file', store=True, group_operator=False)
    checksum = fields.Char(compute='_compute_file', store=True)
    extension = fields.Char(compute='_compute_file', store=True)
    preview = fields.Html(compute='_compute_preview', sanitize=False)

    @api.depends('audio', 'source')
    def _compute_file(self):
        for rec in self.with_context(bin_size=False):
            rec.extension, rec.checksum = (validate_audio(rec.audio, rec.source == 'tts')
                                           if rec.audio else (False, False))

            rec.wav_seconds = 0
            if rec.extension == 'wav':
                with wave.open(io.BytesIO(base64.b64decode(rec.audio)), 'rb') as wav:
                    rec.wav_seconds = wav.getnframes() / wav.getframerate()

    @api.depends('checksum')
    def _compute_preview(self):
        for rec in self:
            rec.preview = False
            if rec._origin.id and rec.checksum:
                rec.preview = (
                    '<audio controls="controls" preload="none" '
                    'src="/web/content/connect.telnyx.sound/%d/audio?unique=%s"></audio>'
                ) % (rec._origin.id, rec.checksum)

    @api.constrains('audio', 'source', 'voice', 'text')
    def _check_source(self):
        for rec in self:
            if rec.source == 'wav' and not rec.audio:
                raise ValidationError('Upload a WAV file.')
            if rec.source == 'tts' and (
                    not rec.voice or not (rec.text or '').strip() or len(rec.text) > MAX_VOICE_SAMPLE_CHARS):
                raise ValidationError(translate(
                    'Choose a voice and enter up to %s characters.', MAX_VOICE_SAMPLE_CHARS))
            if not rec.audio and rec._in_use():
                raise ValidationError('A sound in use must keep its audio.')

    def _in_use(self):
        self.ensure_one()
        return (self.env['connect.telnyx.playlist.line'].sudo().search_count([('sound', '=', self.id)])
                or self.env['connect.telnyx.mailbox'].sudo().search_count([('sound_id', '=', self.id)])
                or self.env['connect.telnyx.callflow'].sudo().search_count([('prompt_sound', '=', self.id)])
                or any(n['type'] in ('sound', 'menu') and n.get('ref') == self.id
                       for version in self.env['connect.telnyx.callflow'].sudo().search(
                           [('published_version_id', '!=', False)]).published_version_id
                       for n in version.graph))

    @api.ondelete(at_uninstall=False)
    def _prevent_removing_sound_in_use(self):
        for rec in self:
            if rec._in_use():
                raise ValidationError('Remove this sound from its playlists, mailboxes and call flows first.')

    def action_generate(self):
        self.ensure_one()
        if not self.env.su and not self.env.user.has_group('connect.group_admin'):
            raise AccessError('Only Connect administrators can generate speech.')
        check_access(self, 'write')
        if self.source != 'tts':
            raise ValidationError('Choose Text to speech first.')
        sample = self.env['connect.settings']._telnyx_voice_sample(self.voice, self.text)
        extension, _digest = validate_audio(sample['audio'], True)
        self.write({'audio': sample['audio'], 'filename': f'speech-{self.id}.{extension}'})
        return True

    def _signature(self, expires):
        self.ensure_one()
        return tools.hmac(self.sudo().env, 'connect.telnyx.sound', (self.id, self.checksum, expires))

    def _media_url(self):
        self.ensure_one()
        expires = int(time.time()) + MEDIA_LIFETIME
        base = self.env['connect.settings'].sudo().get_param('api_url')
        return callback_url(base, f'telnyx/media/sound/{self.id}.{self.extension}'
                       f'?expires={expires}&media_sig={self._signature(expires)}')

    def _play(self, response):
        self.ensure_one()
        if self.checksum:
            response.play(self._media_url(), continueOnError=True)


class Playlist(models.Model):
    _name = 'connect.telnyx.playlist'
    _description = 'Telnyx Playlist'
    _order = 'name, id'

    name = fields.Char(required=True)
    lines = fields.One2many('connect.telnyx.playlist.line', 'playlist', copy=True)

    def _play(self, response):
        for line in self.lines:
            line.sound._play(response)


class PlaylistLine(models.Model):
    _name = 'connect.telnyx.playlist.line'
    _description = 'Telnyx Playlist Track'
    _order = 'sequence, id'

    playlist = fields.Many2one('connect.telnyx.playlist', required=True, ondelete='cascade')
    sequence = fields.Integer(default=10)
    sound = fields.Many2one('connect.telnyx.sound', required=True, ondelete='restrict')
    preview = fields.Html(related='sound.preview', sanitize=False)

    @api.constrains('sound')
    def _check_ready(self):
        for line in self:
            if not line.sound.checksum:
                raise ValidationError('Generate or upload audio before adding it to a playlist.')
