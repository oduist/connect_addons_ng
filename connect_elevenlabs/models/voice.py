from urllib.parse import urlsplit

from markupsafe import Markup

from odoo import api, fields, models, release
from odoo.exceptions import ValidationError


class ElevenlabsVoice(models.Model):
    _name = 'connect.elevenlabs_voice'
    _order = 'name, id'
    _description = 'ElevenLabs voice'

    voice_id = fields.Char(readonly=True)
    name = fields.Char(readonly=True)
    language = fields.Char(readonly=True)
    accent = fields.Char(readonly=True)
    age = fields.Char(readonly=True)
    gender = fields.Char(readonly=True)
    preview_url = fields.Char(readonly=True)
    preview_audio = fields.Html(compute='_compute_preview_audio', string='Preview Audio', sanitize=False)
    description = fields.Char()
    available = fields.Boolean(default=True, readonly=True)
    category = fields.Char(readonly=True)

    if release.version_info[0] >= 19:
        _voice_id_unique = models.Constraint('UNIQUE(voice_id)', 'This Voice is already added!')
    else:
        _sql_constraints = [('voice_id_unique', 'UNIQUE(voice_id)', 'This Voice is already added!')]

    @api.depends('preview_url')
    def _compute_preview_audio(self):
        for record in self:
            record.preview_audio = False
            if record.preview_url and urlsplit(record.preview_url).scheme == 'https':
                record.preview_audio = Markup(
                    '<audio controls preload="none"><source src="%s" type="audio/mpeg"/></audio>'
                ) % record.preview_url

    @api.model
    def get_voices(self):
        settings = self.env['connect.settings']
        settings._check_elevenlabs_admin()
        client = settings._elevenlabs_api()
        # The voice catalog is read-only even for administrators. Elevate
        # only provider-derived values, after checking the import permission.
        known = {v.voice_id: v for v in self.sudo().search([])}
        seen = set()
        new = []
        for voice in client.pages('get_user_voices_v2', 'voices', query={'page_size': 100},
                                  cursor='next_page_token', token='next_page_token'):
            uid = voice.get('voice_id')
            if not uid or uid in seen:
                raise ValidationError('Invalid or duplicate voice in ElevenLabs response.')
            seen.add(uid)
            labels = voice.get('labels') or {}
            vals = {
                'name': voice.get('name') or uid,
                'language': labels.get('language') or (voice.get('fine_tuning') or {}).get('language'),
                'accent': labels.get('accent'), 'age': labels.get('age'), 'gender': labels.get('gender'),
                'preview_url': voice.get('preview_url'), 'available': True, 'category': voice.get('category'),
                'description': voice.get('description') or labels.get('description'),
            }
            if uid in known:
                known[uid].write(vals)
            else:
                new.append(dict(vals, voice_id=uid))
        self.create(new)
        if seen:
            self.sudo().search([('voice_id', 'not in', list(seen)), ('available', '=', True)]).write({'available': False})
        return len(seen)
