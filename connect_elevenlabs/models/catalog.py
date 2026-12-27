from odoo import api, fields, models, release
from odoo.exceptions import ValidationError


class ElevenLabsModel(models.Model):
    _name = 'connect.elevenlabs_model'
    _description = 'ElevenLabs model or pronunciation dictionary'
    _order = 'kind, deprecated, name'

    name = fields.Char(required=True)
    remote_id = fields.Char(required=True, index=True)
    kind = fields.Selection([
        ('llm', 'Language model'), ('tts', 'Speech synthesis'),
        ('stt', 'Speech recognition'), ('dictionary', 'Pronunciation dictionary'),
    ], required=True)
    version_id = fields.Char(string='Dictionary version')
    languages = fields.Char()
    max_tokens = fields.Integer()
    reasoning = fields.Char(string='Reasoning levels')
    deprecated = fields.Boolean()
    replacement = fields.Char()
    available = fields.Boolean(default=True)
    refreshed_at = fields.Datetime()

    if release.version_info[0] >= 19:
        _model_unique = models.Constraint('UNIQUE(kind, remote_id)', 'Duplicate ElevenLabs resource.')
    else:
        _sql_constraints = [('model_unique', 'UNIQUE(kind, remote_id)', 'Duplicate ElevenLabs resource.')]

    @api.model
    def _refresh(self, kind, entries):
        catalog = self.search([('kind', '=', kind)])
        known = {item.remote_id: item for item in catalog}
        seen = set()
        now = fields.Datetime.now()
        new = []
        for vals in entries:
            uid = vals['remote_id']
            if not uid or uid in seen:
                raise ValidationError('The ElevenLabs catalog contains a missing or duplicate identifier.')
            seen.add(uid)
            vals.update(refreshed_at=now, available=True)
            if uid in known:
                known[uid].write(vals)
            else:
                new.append(dict(vals, kind=kind))
        self.create(new)
        # Keep every reference. An empty response can reflect missing permissions.
        if seen:
            catalog.filtered(lambda rec: rec.available and rec.remote_id not in seen).write({'available': False})
        return len(seen)

    @api.model
    def _load_models(self, client):
        items = client.request('list_available_llms')['llms']
        llms = []
        for item in items:
            info = item.get('deprecation_info') or {}
            llms.append(dict(
                remote_id=item['llm'], name=item['llm'], max_tokens=item.get('max_tokens_limit') or 0,
                deprecated=bool(info.get('is_deprecated')), replacement=info.get('replacement_model'),
                reasoning=', '.join(item.get('available_reasoning_efforts') or []),
            ))
        count = self._refresh('llm', llms)
        models = client.request('get_models')
        for kind, capability in [('tts', 'can_do_text_to_speech'), ('stt', 'can_do_speech_to_text')]:
            entries = []
            for item in models:
                uid = item['model_id']
                if not item.get(capability) and not (kind == 'stt' and uid.startswith('scribe_')):
                    continue
                entries.append(dict(remote_id=uid, name=item.get('name') or uid,
                                    languages=', '.join(
                                        lang['language_id'] for lang in item.get('languages') or []
                                        if lang.get('language_id'))))
            count += self._refresh(kind, entries)
        return count

    @api.model
    def _load_dictionaries(self, client):
        return self._refresh('dictionary', (
            dict(remote_id=item['id'], name=item['name'], version_id=item['latest_version_id'])
            for item in client.pages('get_pronunciation_dictionaries_metadata',
                                     'pronunciation_dictionaries', query={'page_size': 100})
            if not item.get('archived_time_unix')
        ))

    def _locators(self):
        if any(m.kind != 'dictionary' or not m.version_id or not m.available for m in self):
            raise ValidationError('Select available, versioned pronunciation dictionaries.')
        return [{'pronunciation_dictionary_id': m.remote_id, 'version_id': m.version_id} for m in self]
