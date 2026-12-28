from odoo.addons.connect import compat
import json

from odoo import Command, api, fields, models
from odoo.exceptions import ValidationError

from ..api.changes import adopt, compare, digest, merge, parse_object, redact, snapshot
from .agent import language_code
from .settings import ADMIN, notice


# Only update fields actually returned by the API. Omitted values, e.g.
# scoped settings, must not reset a local preference.
MAPPING = {
    'conversation_config.agent': ['language', 'first_message', 'disable_first_message_interruptions'],
    'conversation_config.agent.prompt': ['llm', 'temperature', 'max_tokens'],
    'conversation_config.asr': ['user_input_audio_format'],
    'conversation_config.tts': ['stability', 'speed', 'similarity_boost'],
    'conversation_config.conversation': ['max_duration_seconds', 'text_only'],
    'conversation_config.turn': ['turn_timeout', 'silence_end_call_timeout', 'turn_eagerness'],
    'platform_settings.call_limits': ['agent_concurrency_limit', 'daily_limit'],
}


def _speech_model_for_language(model_id, language):
    """ElevenAgents switches Flash/Turbo versions for additional languages."""
    for family in ('eleven_flash_v2', 'eleven_turbo_v2'):
        if model_id in (family, family + '_5'):
            return family if language == 'en' else family + '_5'
    return model_id


def _check_extension(extra, form, path=()):
    """Keep JSON additions separate from values validated by the form."""
    for key, value in extra.items():
        field = (*path, key)
        if field in {
            ('conversation_config', 'agent', 'prompt', 'backup_llm_config'),
            ('conversation_config', 'conversation', 'dtmf_input_settings'),
            ('conversation_config', 'tts', 'voice_id'),
            ('conversation_config', 'tts', 'model_id'),
            ('conversation_config', 'tts', 'pronunciation_dictionary_locators'),
        }:
            raise ValidationError('Use the agent form for %s.' % '.'.join(field))
        if field == ('conversation_config', 'tts') and key not in form:
            raise ValidationError('Select a voice before adding synthesis settings.')
        if key not in form or path[-1:] == ('dynamic_variable_placeholders',):
            continue
        if not isinstance(form[key], dict) or not isinstance(value, dict):
            raise ValidationError('Use the agent form for %s.' % '.'.join(field))
        _check_extension(value, form[key], field)


def _visible(value):
    """A withheld field has no value that can replace an Odoo preference."""
    if isinstance(value, dict):
        return {key: _visible(item) for key, item in value.items() if item != {'withheld': True}}
    if isinstance(value, list):
        return [_visible(item) for item in value]
    return value


class AgentSync(models.Model):
    _inherit = 'connect.elevenlabs_agent'

    baseline = compat.Json(groups=ADMIN, readonly=True, copy=False)
    review_token = fields.Char(groups=ADMIN, readonly=True, copy=False)
    review = fields.Text(string='Changes to review', groups=ADMIN, readonly=True, copy=False)
    advanced_config = fields.Text(groups=ADMIN, string='Additional settings (JSON)', copy=False)
    remote_details = fields.Text(groups=ADMIN, string='Remote configuration', readonly=True, copy=False)
    branch_id = fields.Char(groups=ADMIN, copy=False, readonly=True)
    version_id = fields.Char(groups=ADMIN, copy=False, readonly=True)
    main_branch_id = fields.Char(groups=ADMIN, copy=False, readonly=True)
    include_delivery = fields.Boolean(groups=ADMIN, copy=False, string='Publish agent webhooks')
    dictionary_versions = compat.Json(groups=ADMIN, readonly=True, copy=False)

    def _agent_locators(self):
        self.ensure_one()
        selected = {doc.remote_id: doc for doc in self.dictionary_ids}
        pinned = []
        for locator in self.dictionary_versions or []:
            if selected.pop(locator['pronunciation_dictionary_id'], None):
                pinned.append(locator)
        for doc in sorted(selected.values(), key=lambda row: row.id):
            pinned.extend(doc._locators())
        return pinned

    def action_refresh_dictionary_versions(self):
        self.ensure_one()
        self.env['connect.settings']._check_elevenlabs_admin()
        latest = {row['pronunciation_dictionary_id']: row for row in self.dictionary_ids._locators()}
        self.dictionary_versions = [latest[row['pronunciation_dictionary_id']] for row in self._agent_locators()]
        return notice('Dictionary versions updated locally. Review changes before publishing.')

    def _local_config(self):
        self.ensure_one()
        self.env['connect.settings']._check_elevenlabs_admin()
        agent = self.with_context(lang='en_US', sync_knowledge_links=True)
        desired = {
            'name': self.name,
            'conversation_config': agent._build_conversational_config(),
            'platform_settings': agent._build_platform_settings(),
        }
        extra = parse_object(self.advanced_config)
        if extra.keys() - {'conversation_config', 'platform_settings', 'workflow', 'tags', 'procedures'}:
            raise ValidationError('Use conversation_config, platform_settings, workflow, tags or procedures.')
        for name in ('conversation_config', 'platform_settings', 'workflow', 'procedures'):
            if name in extra and not isinstance(extra[name], dict):
                raise ValidationError('Use a JSON object for %s.' % name)
        if 'tags' in extra and (not isinstance(extra['tags'], list) or
                                any(not isinstance(tag, str) for tag in extra['tags'])):
            raise ValidationError('Use a list of strings for tags.')
        privacy = extra.get('platform_settings', {}).get('privacy', {})
        if not isinstance(privacy, dict) or privacy.keys() & {'zero_retention_mode', 'user_memory'}:
            raise ValidationError('Use the privacy and memory controls for retention and identity settings.')
        if 'workspace_overrides' in extra.get('platform_settings', {}) or redact(extra) != extra:
            raise ValidationError('Use workspace secret references and the separate delivery settings.')
        _check_extension(extra, desired)
        return merge(desired, extra, extend_maps=True)

    def _check_config(self, patch, remote=None):
        config = patch.get('conversation_config') or {}
        agent = config.get('agent') or {}
        prompt = agent.get('prompt') or {}
        effective = merge(_visible((remote or {}).get('conversation_config') or {}), config)
        profile = effective.get('agent') or {}
        catalog = self.env['connect.elevenlabs_model']
        if prompt.keys() & {'llm', 'backup_llm_config', 'max_tokens'}:
            current = profile.get('prompt') or {}
            model_id = current.get('llm') or self.llm
            primary = catalog.search([('kind', '=', 'llm'), ('remote_id', '=', model_id)], limit=1)
            backup = self.fallback_llm
            if ('llm' in prompt and ((primary and (not primary.available or primary.deprecated)) or
                                     (not primary and compat.search_count(catalog, [('kind', '=', 'llm')], limit=1)))):
                raise ValidationError('Choose an active language model from the catalog.')
            if backup and 'backup_llm_config' in prompt and (
                    backup.kind != 'llm' or not backup.available or backup.deprecated):
                raise ValidationError('Choose an active backup language model from the catalog.')
            if backup and backup.remote_id == model_id:
                raise ValidationError('Choose a different language model for fallback.')
            limit = current.get('max_tokens', self.max_tokens)
            if limit and any(m.max_tokens > 0 and limit > m.max_tokens for m in primary | backup):
                raise ValidationError('The token limit exceeds the selected language model capacity.')
        if any(
                t.tool_type != 'system' and not t.tool_id for t in self.tools):
            raise ValidationError('Publish local tools before assigning them to the agent.')
        if (prompt.get('built_in_tools') or {}).get('transfer_to_agent') and any(
                not rule.transfer_to_agent.agent_uid or not (rule.condition or '').strip()
                for rule in self.transfer_to_agent):
            raise ValidationError('Publish each transfer target and enter its transfer condition first.')
        if any(
                not d.knowledge_id or d.state != 'active' for d in self.knowledge_base):
            raise ValidationError('Upload pending knowledge documents first.')
        tts = config.get('tts') or {}
        activated = (config.get('conversation') or {}).get('text_only') is False
        text_only = (effective.get('conversation') or {}).get('text_only', self.text_only)
        if not text_only and (not self.agent_uid or tts or activated or 'language' in agent or 'language_presets' in config):
            if not self.voice or not self.voice.voice_id or (
                    not self.voice.available and (activated or not self.agent_uid or 'voice_id' in tts)):
                raise ValidationError('Select an available voice for this agent.')
            model_id = (effective.get('tts') or {}).get('model_id') or self.model
            language = (profile.get('language') or self.language).lower().split('-')[0]
            expected = _speech_model_for_language(model_id, language)
            if expected != model_id:
                label = dict(self._fields['model'].selection)[expected]
                raise ValidationError('For the primary language %s, select %s or a compatible multilingual '
                                      'model under LLM / TTS.' % (language, label))
            models = {language: model_id}
            for code, preset in (effective.get('language_presets') or {}).items():
                if preset and not ((preset.get('overrides') or {}).get('tts') or {}).get('model_id'):
                    lang = code.lower().split('-')[0]
                    models[lang] = _speech_model_for_language(model_id, lang)
            for speech in catalog.search([('kind', '=', 'tts'), ('remote_id', 'in', sorted(set(models.values())))]):
                if not speech.available or speech.deprecated:
                    raise ValidationError('Select an available synthesis model.')
                supported = {code.strip().lower().split('-')[0] for code in (speech.languages or '').split(',')
                             if code.strip()}
                if supported and any(lang not in supported for lang, uid in models.items() if uid == speech.remote_id):
                    raise ValidationError('Choose a synthesis model supporting all selected languages.')
        if not self.agent_uid and 'procedures' in patch:
            raise ValidationError('Create the agent before attaching procedures.')

    def _remote(self, client):
        self.ensure_one()
        if not self.agent_uid:
            return {}
        query = {'branch_id': self.branch_id} if self.branch_id else {}
        data = client.request('get_agent_route', {'agent_id': self.agent_uid}, query=query)
        if (data.get('agent_id') != self.agent_uid or not isinstance(data.get('conversation_config'), dict)
                or data['conversation_config'].get('withheld')):
            raise ValidationError('Incomplete ElevenLabs agent response.')
        return data

    def _remote_values(self, data):
        data = _visible(data)
        values = {'name': data.get('name') or data['agent_id'], 'memory_mode': 'keep'}
        for path, names in MAPPING.items():
            item = data
            for part in path.split('.'):
                item = item.get(part) or {}
            for name in names:
                if item.get(name) is not None and (
                        self._fields[name].type != 'selection' or item[name] in dict(self._fields[name].selection)):
                    values[name] = item[name]
        config = data['conversation_config']
        tts = config.get('tts') or {}
        if tts.get('voice_id'):
            voices = self.env['connect.elevenlabs_voice']
            uid = tts['voice_id']
            voice = voices.search([('voice_id', '=', uid)], limit=1)
            if not voice:
                voice = voices.create({'name': uid, 'voice_id': uid, 'available': False})
            values['voice'] = voice.id
        if tts.get('model_id') in dict(self._fields['model'].selection):
            values['model'] = tts['model_id']
        if tts.get('agent_output_audio_format') in dict(self._fields['output_audio_format'].selection):
            values['output_audio_format'] = tts['agent_output_audio_format']
        catalog = self.env['connect.elevenlabs_model']
        if 'pronunciation_dictionary_locators' in tts:
            ids = [row['pronunciation_dictionary_id'] for row in tts['pronunciation_dictionary_locators'] or []]
            values['dictionary_versions'] = tts['pronunciation_dictionary_locators'] or []
            values['dictionary_ids'] = [Command.set(catalog.search([
                ('kind', '=', 'dictionary'), ('remote_id', 'in', ids)]).ids)]
        prompt = (config.get('agent') or {}).get('prompt') or {}
        if 'prompt' in prompt:
            suffix = '\n\nLast conversation summary {{previous_topics}}.' + self._transfer_instructions()
            text = prompt['prompt'] or ''
            values.update(use_context=text.endswith(suffix),
                          prompt=text[:-len(suffix)] if text.endswith(suffix) else text)
        if 'tool_ids' in prompt or 'built_in_tools' in prompt:
            tools = self.env['connect.elevenlabs_agent_tool']
            systems = [k for k, v in (prompt.get('built_in_tools') or {}).items() if v]
            linked = tools.search(['|', ('tool_id', 'in', prompt.get('tool_ids') or []),
                                   '&', ('tool_type', '=', 'system'), ('name', 'in', systems)])
            values['tools'] = [Command.set(linked.ids)]
        transfer = (prompt.get('built_in_tools') or {}).get('transfer_to_agent') or {}
        rules = (transfer.get('params') or {}).get('transfers')
        if isinstance(rules, list):
            values['transfer_to_agent'] = [Command.clear()]
            for rule in rules:
                target = self._linked_agent(rule.get('agent_id'))
                if target:
                    values['transfer_to_agent'].append(Command.create({
                        'transfer_to_agent': target.id, 'condition': rule.get('condition')}))
        if 'knowledge_base' in prompt:
            ids = [row['id'] for row in prompt['knowledge_base'] or []]
            docs = self.env['connect.elevenlabs_knowledge'].search([('knowledge_id', 'in', ids)])
            values['knowledge_base'] = [Command.set(docs.ids)]
        if 'backup_llm_config' in prompt:
            ids = (prompt.get('backup_llm_config') or {}).get('order') or []
            values['fallback_llm'] = catalog.search([
                ('kind', '=', 'llm'), ('remote_id', 'in', ids[:1])], limit=1).id
        if prompt.get('rag'):
            values['rag_enabled'] = prompt['rag'].get('enabled', False)
        conversation = config.get('conversation') or {}
        if 'dtmf_input_settings' in conversation:
            dtmf = conversation['dtmf_input_settings']
            values.update(enable_dtmf=dtmf is not None, dtmf_timeout=(dtmf or {}).get('dtmf_input_timeout', 2))
        privacy = (data.get('platform_settings') or {}).get('privacy') or {}
        if 'zero_retention_mode' in privacy:
            values['zero_retention'] = privacy['zero_retention_mode']
        return values

    def _save_baseline(self, local, data, previous=None):
        privacy = (_visible(data.get('platform_settings')) or {}).get('privacy') or {}
        self.write({
            'dictionary_versions': (local['conversation_config'].get('tts') or {}).get(
                'pronunciation_dictionary_locators', self.dictionary_versions),
            'published_zero_retention': privacy.get('zero_retention_mode', self.published_zero_retention),
            'baseline': snapshot(local, data, previous), 'review': False, 'review_token': False,
            'remote_details': json.dumps(redact({key: data[key] for key in (
                'conversation_config', 'platform_settings', 'workflow', 'procedures', 'tags'
            ) if key in data}), ensure_ascii=False, indent=2),
            'version_id': data.get('version_id'), 'branch_id': data.get('branch_id'),
            'main_branch_id': data.get('main_branch_id'),
        })

    @api.model
    def _import_agents(self, client, ids):
        if not ids:
            ids = [agent['agent_id'] for agent in client.pages(
                'get_agents_route', 'agents', query={'page_size': 100, 'archived': False})]
        selected = self.browse()
        skipped = 0
        for uid in dict.fromkeys(ids):
            rec = self._linked_agent(uid)
            if rec and rec.company_id not in self.env.companies:
                skipped += 1
                continue
            if rec:
                try:
                    unchanged = bool(rec.baseline and not rec.advanced_config
                                     and rec._local_config() == rec.baseline['local'])
                except ValidationError:
                    # An incomplete local draft is left for review like any other draft.
                    unchanged = False
                if not unchanged:
                    skipped += 1
                    continue
            if not rec:
                rec = self.create({'name': uid, 'agent_uid': uid, 'use_context': False})
            selected |= rec
        # Load after creating every link so that transfer rules find their targets.
        for rec in selected:
            rec._load_agent(rec._remote(client))
        return len(selected), skipped

    def _load_agent(self, remote):
        values = self._remote_values(remote)
        config = _visible(remote['conversation_config'])
        translations = {}
        if 'language_presets' in config:
            presets = config.get('language_presets') or {}
            selected = []
            # Keep the existing regional choice when multiple Odoo locales
            # correspond to one ElevenLabs language code.
            languages = self.additional_languages | self.env['res.lang'].search([], order='code')
            for language in languages:
                locale = language.code
                key = language_code(locale)
                if key not in presets or key in selected or not language.active:
                    continue
                preset = presets[key] or {}
                overrides = (preset.get('overrides') or {}).get('agent') or {}
                greeting = overrides.get('first_message')
                if greeting is None:
                    greeting = (preset.get('first_message_translation') or {}).get('text')
                # Odoo stores the base first message in en_US regardless of
                # the agent's language. Never overwrite it with an override.
                if not isinstance(greeting, str) or locale == 'en_US':
                    continue
                selected.append(key)
                translations[locale] = greeting
            values['additional_languages'] = [Command.set(languages.filtered(
                lambda lang: lang.code in translations).ids)]
        self.with_context(lang='en_US').write(dict(values, advanced_config=False))
        if 'first_message' in values:
            # A leftover text in a language without a preset would hide the loaded greeting.
            presets = self.additional_languages.mapped('code')
            translations.update({code: False for code, _name in self.env['res.lang'].get_installed()
                                 if code != 'en_US' and code not in presets})
        if translations:
            self._update_greetings(translations)
        self._save_baseline(self._local_config(), remote)

    def action_reload_agent(self):
        if not self.agent_uid:
            raise ValidationError('Select a linked agent.')
        self._load_agent(self._remote(self.env['connect.settings']._elevenlabs_api()))
        return notice('Agent loaded. Unmapped settings remain in ElevenLabs.')

    def _proposal(self, client):
        remote = self._remote(client)
        local = self._local_config()
        if not self.agent_uid:
            delta, report, conflicts = local, json.dumps(redact(local), ensure_ascii=False, indent=2), []
        elif not self.baseline:
            # Previously linked agents have no trusted common ancestor.
            raise ValidationError('Load the remote agent before editing this legacy link. Copy drafts first.')
        else:
            delta, report, conflicts = compare(self.baseline, local, remote)
        if self.include_delivery:
            hooks = self.env['connect.settings']._elevenlabs_hooks()
            delta = merge(delta, {'platform_settings': {
                'workspace_overrides': hooks,
                'overrides': {'enable_conversation_initiation_client_data_from_webhook': True},
            }})
            report += '\nReplace initiation and post-call delivery for this agent.'
        comparable = {key: remote.get(key) for key in (
            'conversation_config', 'platform_settings', 'workflow', 'version_id', 'tags', 'procedures', 'name',
        )}
        token = digest([self.agent_uid, self.branch_id, delta, local, comparable])
        return remote, local, delta, report, conflicts, token

    def action_review(self):
        client = self.env['connect.settings']._elevenlabs_api()
        remote, local, delta, report, conflicts, token = self._proposal(client)
        self.write({'review': report, 'review_kind': 'publish', 'review_token': token if delta and not conflicts else False})
        if self.agent_uid and not delta and not conflicts and local != self.baseline['local']:
            # There is nothing to publish. Otherwise the draft would block version actions and imports.
            self.baseline = adopt(self.baseline, local, remote)
        return notice('Resolve conflicting fields before publishing.' if conflicts else 'Review the Publication tab.',
                      'warning' if conflicts else 'success')

    def _check_release(self, token):
        if not self.review_token or self.review_token != token:
            raise ValidationError('The draft or remote configuration changed. Review it again.')

    def update_elevenlabs_agent(self):
        self.ensure_one()
        settings = self.env['connect.settings']
        client = settings._elevenlabs_api()
        # New calls reference this agent. FOR UPDATE would block them until ElevenLabs answers.
        self.env.cr.execute('SELECT id FROM connect_elevenlabs_agent WHERE id = %s FOR NO KEY UPDATE', (self.id,))
        remote, local, delta, report, conflicts, token = self._proposal(client)
        self._check_release(token)
        if conflicts or not delta:
            raise ValidationError('Resolve conflicts or make changes before publishing.')
        self._check_config(delta, remote)
        if self.agent_uid:
            result = client.request('patch_agent_settings_route', {'agent_id': self.agent_uid},
                                    query={'branch_id': self.branch_id} if self.branch_id else {}, body=delta)
        else:
            settings._elevenlabs_check_conflict()
            result = client.request('create_agent_route', body=delta)
            self.agent_uid = result['agent_id']
            settings._elevenlabs_owned('agent', self.agent_uid, add=True)
        if not result.get('conversation_config'):
            try:
                result = self._remote(client)
            except ValidationError:
                # A successful write must not be repeated because a follow-up GET
                # failed or returned an incomplete agent.
                result = merge(remote, delta)
        self.include_delivery = False
        self._save_baseline(local, result, self.baseline)
        return notice('Agent published.')

    def action_detach_agent(self):
        self.env['connect.settings']._check_elevenlabs_admin()
        self.write({'agent_uid': False, 'baseline': False, 'review': False, 'review_token': False,
                    'published_zero_retention': False, 'include_delivery': False,
                    'remote_details': False, 'el_virtual_number_uid': False, 'branch_id': False,
                    'main_branch_id': False, 'version_id': False, 'review_kind': False, 'release_review': False,
                    'branch_inventory': False, 'target_branch': False, 'source_branch': False,
                    'restore_version': False})
        return notice('Local link detached. Remote resources are unchanged.')

    def delete_elevenlabs_agent(self):
        self.ensure_one()
        settings = self.env['connect.settings']
        if not settings._elevenlabs_owned('agent', self.agent_uid):
            raise ValidationError('This agent was not created by this database.')
        client = settings._elevenlabs_api()
        data = self._remote(client)
        if data.get('phone_numbers') or data.get('whatsapp_accounts') or self._sip_number(client).get('assigned_agent'):
            raise ValidationError('Detach phone numbers and messaging channels before deleting the agent.')
        settings._elevenlabs_check_conflict(self)
        client.request('delete_agent_route', {'agent_id': self.agent_uid})
        settings._elevenlabs_owned('agent', self.agent_uid, remove=True)
        self.action_detach_agent()
        return notice('Remote agent deleted. Local draft retained.')

    def action_set_agent_hooks(self):
        self.ensure_one()
        self.env['connect.settings']._check_elevenlabs_admin()
        self.include_delivery = True
        return self.action_review()
