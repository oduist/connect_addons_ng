import json

from odoo import Command, api, fields, models
from odoo.exceptions import ValidationError

from ..api.changes import compare, digest, merge, parse_object, redact, snapshot
from ..api.client import ProviderError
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


class AgentSync(models.Model):
    _inherit = 'connect.elevenlabs_agent'

    baseline = fields.Json(groups=ADMIN, readonly=True, copy=False)
    review_token = fields.Char(groups=ADMIN, readonly=True, copy=False)
    review = fields.Text(string='Changes to review', groups=ADMIN, readonly=True, copy=False)
    advanced_config = fields.Text(groups=ADMIN, string='Additional settings (JSON)', copy=False)
    remote_details = fields.Text(groups=ADMIN, string='Remote configuration', readonly=True, copy=False)
    branch_id = fields.Char(groups=ADMIN, copy=False, readonly=True)
    version_id = fields.Char(groups=ADMIN, copy=False, readonly=True)
    main_branch_id = fields.Char(groups=ADMIN, copy=False, readonly=True)
    enable_versioning = fields.Boolean(groups=ADMIN, default=True)
    include_delivery = fields.Boolean(groups=ADMIN, copy=False, string='Publish agent webhooks')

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
        for name in ('conversation_config', 'platform_settings', 'workflow'):
            if name in extra and not isinstance(extra[name], dict):
                raise ValidationError('Use a JSON object for %s.' % name)
        privacy = extra.get('platform_settings', {}).get('privacy', {})
        if not isinstance(privacy, dict) or privacy.keys() & {'zero_retention_mode', 'user_memory'}:
            raise ValidationError('Use the privacy and memory controls for retention and identity settings.')
        if 'workspace_overrides' in extra.get('platform_settings', {}) or redact(extra) != extra:
            raise ValidationError('Use workspace secret references and the separate delivery settings.')
        return merge(desired, extra)

    def _check_config(self, patch):
        prompt = ((patch.get('conversation_config') or {}).get('agent') or {}).get('prompt') or {}
        if ('llm' in prompt and self.llm_warning) or (
                'backup_llm_config' in prompt and self.fallback_llm and (
                    self.fallback_llm.kind != 'llm' or self.fallback_llm.deprecated or not self.fallback_llm.available)):
            raise ValidationError('Choose an active language model from the catalog.')
        if any(
                t.tool_type != 'system' and not t.tool_id for t in self.tools):
            raise ValidationError('Publish local tools before assigning them to the agent.')
        if any(
                not d.knowledge_id or d.state != 'active' for d in self.knowledge_base):
            raise ValidationError('Upload pending knowledge documents first.')
        tts = patch.get('conversation_config', {}).get('tts') or {}
        if not self.text_only and (not self.agent_uid or tts):
            if not self.voice or not self.voice.available or not self.voice.voice_id:
                raise ValidationError('Select an available voice for this agent.')
            if self.model in ('eleven_turbo_v2', 'eleven_flash_v2') and self.language != 'en':
                raise ValidationError('Choose a multilingual model for this language.')
        if not self.agent_uid and 'procedures' in patch:
            raise ValidationError('Create the agent before attaching procedures.')

    def _remote(self, client):
        self.ensure_one()
        if not self.agent_uid:
            return {}
        query = {'branch_id': self.branch_id} if self.branch_id else {}
        data = client.request('get_agent_route', {'agent_id': self.agent_uid}, query=query)
        if data.get('agent_id') != self.agent_uid or not isinstance(data.get('conversation_config'), dict):
            raise ValidationError('Incomplete ElevenLabs agent response.')
        return data

    def _remote_values(self, data):
        values = {'name': data.get('name') or data['agent_id'], 'memory_mode': 'keep'}
        for path, names in MAPPING.items():
            item = data
            for part in path.split('.'):
                item = item.get(part) or {}
            for name in names:
                if item.get(name) is not None:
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
            values['dictionary_ids'] = [Command.set(catalog.search([
                ('kind', '=', 'dictionary'), ('remote_id', 'in', ids)]).ids)]
        prompt = (config.get('agent') or {}).get('prompt') or {}
        if 'prompt' in prompt:
            suffix = '\n\nLast conversation summary {{previous_topics}}.' + self._transfer_instructions()
            text = prompt['prompt'] or ''
            values.update(use_context=text.endswith(suffix), prompt=text.removesuffix(suffix))
        if 'tool_ids' in prompt or 'built_in_tools' in prompt:
            tools = self.env['connect.elevenlabs_agent_tool']
            systems = [k for k, v in (prompt.get('built_in_tools') or {}).items() if v]
            linked = tools.search(['|', ('tool_id', 'in', prompt.get('tool_ids') or []),
                                   '&', ('tool_type', '=', 'system'), ('name', 'in', systems)])
            values['tools'] = [Command.set(linked.ids)]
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
        privacy = (data.get('platform_settings') or {}).get('privacy') or {}
        self.write({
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
        imported = skipped = 0
        for uid in dict.fromkeys(ids):
            rec = self._linked_agent(uid)
            if rec and rec.company_id not in self.env.companies:
                skipped += 1
                continue
            if rec and (not rec.baseline or rec.advanced_config or rec._local_config() != rec.baseline['local']):
                skipped += 1
                continue
            if not rec:
                rec = self.create({'name': uid, 'agent_uid': uid, 'use_context': False})
            rec._load_agent(rec._remote(client))
            imported += 1
        return imported, skipped

    def _load_agent(self, remote):
        self.with_context(lang='en_US').write(dict(self._remote_values(remote), advanced_config=False))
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
        token = digest([self.agent_uid, self.branch_id, self.enable_versioning, delta, local, comparable])
        return remote, local, delta, report, conflicts, token

    def action_review(self):
        client = self.env['connect.settings']._elevenlabs_api()
        remote, local, delta, report, conflicts, token = self._proposal(client)
        self.write({'review': report, 'review_kind': 'publish', 'review_token': token if delta and not conflicts else False})
        return notice('Resolve conflicting fields before publishing.' if conflicts else 'Review the Publication tab.',
                      'warning' if conflicts else 'success')

    def _check_release(self, token):
        if not self.review_token or self.review_token != token:
            raise ValidationError('The draft or remote configuration changed. Review it again.')

    def update_elevenlabs_agent(self):
        self.ensure_one()
        settings = self.env['connect.settings']
        client = settings._elevenlabs_api()
        self.env.cr.execute('SELECT id FROM connect_elevenlabs_agent WHERE id = %s FOR UPDATE', (self.id,))
        remote, local, delta, report, conflicts, token = self._proposal(client)
        self._check_release(token)
        if conflicts or not delta:
            raise ValidationError('Resolve conflicts or make changes before publishing.')
        self._check_config(delta)
        if self.agent_uid:
            result = client.request('patch_agent_settings_route', {'agent_id': self.agent_uid},
                                    query={'branch_id': self.branch_id} if self.branch_id else {}, body=delta)
        else:
            result = client.request('create_agent_route', query={'enable_versioning': self.enable_versioning},
                                    body=delta)
            self.agent_uid = result['agent_id']
            settings._elevenlabs_owned('agent', self.agent_uid, add=True)
        if not result.get('conversation_config'):
            try:
                result = self._remote(client)
            except ProviderError:
                # A successful write must not be repeated because a follow-up GET failed.
                result = merge(remote, delta)
        self.include_delivery = False
        self._save_baseline(local, result, self.baseline)
        return notice('Agent published.')

    def action_detach_agent(self):
        self.env['connect.settings']._check_elevenlabs_admin()
        self.write({'agent_uid': False, 'baseline': False, 'review': False, 'review_token': False,
                    'published_zero_retention': False, 'include_delivery': False,
                    'remote_details': False, 'el_virtual_number_uid': False, 'branch_id': False,
                    'main_branch_id': False, 'version_id': False})
        return notice('Local link detached. Remote resources are unchanged.')

    def delete_elevenlabs_agent(self):
        self.ensure_one()
        settings = self.env['connect.settings']
        if not settings._elevenlabs_owned('agent', self.agent_uid):
            raise ValidationError('This agent was not created by this database.')
        client = settings._elevenlabs_api()
        data = self._remote(client)
        if data.get('phone_numbers') or data.get('whatsapp_accounts') or self.el_virtual_number_uid:
            raise ValidationError('Detach phone numbers and messaging channels before deleting the agent.')
        client.request('delete_agent_route', {'agent_id': self.agent_uid})
        settings._elevenlabs_owned('agent', self.agent_uid, remove=True)
        self.action_detach_agent()
        return notice('Remote agent deleted. Local draft retained.')

    def action_set_agent_hooks(self):
        self.ensure_one()
        self.env['connect.settings']._check_elevenlabs_admin()
        self.include_delivery = True
        return self.action_review()
