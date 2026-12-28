from copy import deepcopy
import json
from unittest.mock import Mock, patch

from psycopg2.extensions import TransactionRollbackError

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged

from ..api.changes import compare, merge, snapshot
from ..api.client import ProviderError
from ..models.agent import language_code


@tagged('post_install', '-at_install')
class TestAgentSync(TransactionCase):
    def setUp(self):
        super().setUp()
        self.settings = self.env['connect.settings'].sudo()
        self.agents = self.env['connect.elevenlabs_agent'].sudo()
        self.client = Mock()
        factory = patch.object(type(self.settings), '_elevenlabs_api', return_value=self.client)
        factory.start()
        self.addCleanup(factory.stop)
        self.remote = {
            'agent_id': 'agent_remote', 'name': 'Remote',
            'conversation_config': {'agent': {
                'first_message': 'Welcome', 'language': 'en',
                'prompt': {'prompt': 'Ask me', 'llm': 'gemini-3.5-flash', 'tool_ids': ['external']},
            }, 'turn': {'turn_eagerness': 'patient'}, 'tts': {'voice_id': 'remote_voice'}},
            'platform_settings': {'workspace_overrides': {
                'conversation_initiation_client_data_webhook': {'request_headers': {'secret': 'private'}}}},
        }
        self.writes = []
        self.client.request.side_effect = self._request
        self.client.pages.return_value = [{'agent_id': 'agent_remote'}]

    def _request(self, operation, path=None, query=None, body=None, **kw):
        if operation == 'patch_agent_settings_route':
            self.writes.append(body)
            self.remote = merge(self.remote, body)
        elif operation != 'get_agent_route':
            self.fail(operation)
        return deepcopy(self.remote)

    def _import(self):
        self.assertEqual(self.agents._import_agents(self.client, []), (1, 0))
        return self.agents.search([('agent_uid', '=', self.remote['agent_id'])])

    def test_create_reads_initial_version_and_targets_it_on_the_next_edit(self):
        agent = self.agents.create({'name': 'New agent', 'text_only': True})
        config = agent._local_config()
        self.remote = dict(config, agent_id='agent_new', main_branch_id='main', branch_id='main', version_id='v1')
        self.client.request.side_effect = [{'agent_id': 'agent_new'}, deepcopy(self.remote)]
        agent.action_review()
        agent.update_elevenlabs_agent()
        create, read = self.client.request.call_args_list
        self.assertEqual(create.args, ('create_agent_route',))
        self.assertEqual(create.kwargs, {'body': config})
        self.assertEqual(read.args, ('get_agent_route', {'agent_id': 'agent_new'}))
        self.assertEqual((agent.main_branch_id, agent.branch_id, agent.version_id), ('main', 'main', 'v1'))
        self.assertTrue(self.settings._elevenlabs_owned('agent', agent.agent_uid))

        self.client.request.side_effect = self._request
        agent.name = 'Edited'
        agent.action_review()
        agent.update_elevenlabs_agent()
        self.client.request.assert_called_with('patch_agent_settings_route', {'agent_id': 'agent_new'},
                                               query={'branch_id': 'main'}, body={'name': 'Edited'})

    def test_database_conflict_is_found_before_a_resource_is_created(self):
        agent = self.agents.create({'name': 'New agent', 'text_only': True})
        agent.action_review()
        tool = self.env['connect.elevenlabs_agent_tool'].sudo().create({
            'name': 'conflict_tool', 'description': 'Test', 'tool_type': 'client'})
        self.client.request.reset_mock()
        with patch.object(type(self.settings), '_elevenlabs_check_conflict', autospec=True,
                          side_effect=TransactionRollbackError()):
            for action in (agent.update_elevenlabs_agent, tool.update_elevenlabs_tool):
                with self.assertRaises(TransactionRollbackError):
                    action()
        self.client.request.assert_not_called()

    def test_tool_row_is_locked_before_creation(self):
        tool = self.env['connect.elevenlabs_agent_tool'].sudo().create({
            'name': 'locked_tool', 'description': 'Test', 'tool_type': 'client'})
        steps = []
        run = self.env.cr.execute

        def execute(query, *args, **kwargs):
            if 'FOR NO KEY UPDATE' in str(query):
                steps.append(str(query).split()[3])
            elif 'ROLLBACK TO SAVEPOINT elevenlabs_conflict' in str(query):
                steps.append('released')
            return run(query, *args, **kwargs)

        self.client.request.side_effect = lambda operation, *args, **kwargs: steps.append(operation) or {'id': 'tool_locked'}
        with patch.object(self.env.cr, 'execute', side_effect=execute):
            tool.update_elevenlabs_tool()
        # Caller lookups of other providers write to the settings row during the request.
        self.assertEqual(steps, [tool._table, 'connect_settings', 'released', 'add_tool_route'])

    def test_publication_does_not_block_new_calls_of_the_agent(self):
        agent = self._import()
        agent.first_message = 'Hello'
        agent.action_review()
        with patch.object(self.env.cr, 'execute', wraps=self.env.cr.execute) as execute:
            agent.update_elevenlabs_agent()
        locks = [str(call.args[0]) for call in execute.call_args_list if 'UPDATE' in str(call.args[0])
                 and 'SELECT id FROM connect_elevenlabs_agent' in str(call.args[0])]
        self.assertEqual(len(locks), 1)
        # A foreign key check waits for FOR UPDATE only.
        self.assertIn('FOR NO KEY UPDATE', locks[0])

    def test_read_only_import_minimal_patch_and_stale_review(self):
        first = self._import()
        self.assertEqual(first, self._import())
        self.assertNotIn('private', first.remote_details)
        first.first_message = 'Hello'
        self.assertEqual(self.agents._import_agents(self.client, []), (0, 1))
        first.action_review()
        self.remote['conversation_config']['agent']['prompt']['tool_ids'].append('other')
        with self.assertRaises(ValidationError):
            first.update_elevenlabs_agent()
        self.assertFalse(self.writes)
        first.action_review()
        first.update_elevenlabs_agent()
        self.assertEqual(self.writes, [{'conversation_config': {'agent': {'first_message': 'Hello'}}}])
        self.assertEqual(self.remote['conversation_config']['agent']['prompt']['tool_ids'], ['external', 'other'])
        first.action_review()
        self.assertFalse(first.review_token)

    def test_conflict_and_deleted_agent(self):
        rec = self._import()
        rec.name = 'Local'
        self.remote['name'] = 'Externally edited'
        rec.action_review()
        self.assertIn('Conflict', rec.review)
        with self.assertRaises(ValidationError):
            rec.update_elevenlabs_agent()
        with self.assertRaises(ValidationError):
            rec.delete_elevenlabs_agent()
        self.client.request.side_effect = ProviderError('get_agent_route', 404)
        with self.assertRaises(ProviderError):
            rec.action_review()
        self.assertFalse(self.writes)
        rec.action_detach_agent()
        self.assertFalse(rec.agent_uid)
        self.assertFalse(rec.baseline)

    def test_tool_link_keeps_external_ids(self):
        rec = self._import()
        tool = self.env['connect.elevenlabs_agent_tool'].create({
            'name': 'linked_test', 'tool_type': 'linked', 'description': 'Outside', 'tool_id': 'local'})
        rec.tools = [Command.link(tool.id)]
        self.remote['conversation_config']['agent']['prompt']['tool_ids'].append('second')
        rec.action_review()
        rec.update_elevenlabs_agent()
        self.assertEqual(self.writes, [
            {'conversation_config': {'agent': {'prompt': {'tool_ids': ['external', 'second', 'local']}}}}])
        with self.assertRaises(ValidationError):
            tool.delete_elevenlabs_tool()
        with self.assertRaises(ValidationError):
            tool.remove_all_from_elevenlabs()
        tool.unlink()
        self.assertEqual(len(self.writes), 1)

    def test_catalog_permissions_and_preserved_ids(self):
        catalog = self.env['connect.elevenlabs_model']
        catalog._refresh('llm', [{'remote_id': 'known', 'name': 'Known'}])
        catalog._refresh('llm', [{'remote_id': 'known', 'name': 'Known'}])
        catalog._refresh('llm', [])
        user = new_test_user(self.env, login='el_sync_reader', groups='connect.group_user')
        entry = catalog.with_user(user).search([('remote_id', '=', 'known')])
        self.assertTrue(entry.available)
        with self.assertRaises(AccessError):
            entry.write({'name': 'Unsafe'})
        with self.assertRaises(AccessError):
            self._import().with_user(user).action_detach_agent()

    def test_partial_publish_keeps_unseen_remote_edits_as_conflicts(self):
        agent = self._import()
        self.remote['conversation_config']['agent']['first_message'] = 'Remote edit'
        agent.name = 'New title'
        agent.action_review()
        agent.update_elevenlabs_agent()
        self.assertEqual(self.writes, [{'name': 'New title'}])
        agent.first_message = 'Conflicting local edit'
        agent.action_review()
        self.assertIn('Conflict', agent.review)
        with self.assertRaises(ValidationError):
            agent.update_elevenlabs_agent()
        self.assertEqual(len(self.writes), 1)
        agent.action_reload_agent()
        self.assertEqual(agent.first_message, 'Remote edit')

    def test_memory_is_opt_in_and_verified(self):
        agent = self._import()
        self.assertFalse(agent._chat_user_id())
        agent.memory_mode = 'enable'
        agent.action_review()
        agent.update_elevenlabs_agent()
        self.assertEqual(self.writes, [{'platform_settings': {'privacy': {'user_memory': {
            'enabled': True, 'scale': 'minimal',
            'identity_policy': {'rules': [{'verification_method': 'workspace_asserted'}]},
        }}}}])
        uid = agent._chat_user_id()
        self.assertTrue(uid)
        self.assertEqual(uid, agent._chat_user_id())
        agent.zero_retention = True
        self.assertFalse(agent._chat_user_id())
        with self.assertRaises(ValidationError):
            agent.action_review()
        agent.memory_mode = 'disable'
        agent.action_review()
        agent.update_elevenlabs_agent()
        self.assertFalse(self.writes[-1]['platform_settings']['privacy']['user_memory']['enabled'])
        agent.advanced_config = '{"platform_settings":{"privacy":{"zero_retention_mode":false}}}'
        with self.assertRaises(ValidationError):
            agent.action_review()

    def test_only_selected_workspace_memory_retention_changes(self):
        rec = self.settings._elevenlabs_settings()
        self.client.request.side_effect = None
        self.client.request.return_value = {'user_memory': {'retention_days': 90}}
        rec.elevenlabs_read_memory_policy()
        self.assertEqual(rec.elevenlabs_memory_current, '90 days')
        self.client.request.assert_called_once_with('get_settings_route')
        rec.elevenlabs_memory_days = -1
        with self.assertRaises(ValidationError):
            rec.elevenlabs_apply_memory_policy()
        rec.elevenlabs_memory_days = 60
        rec.elevenlabs_apply_memory_policy()
        self.client.request.assert_called_with('update_settings_route', body={'user_memory': {'retention_days': 60}})

    def test_import_voices_twice_with_real_admin_acl(self):
        admin = new_test_user(self.env, login='el_voice_admin', groups='connect.group_admin')
        voices = self.env['connect.elevenlabs_voice'].with_user(admin)
        self.client.pages.return_value = [{'voice_id': 'qa_voice_1', 'name': 'First'},
                                          {'voice_id': 'qa_voice_2', 'name': 'Second'}]
        self.assertEqual(voices.get_voices(), 2)
        linked = voices.search([('voice_id', '=', 'qa_voice_1')])
        self.assertEqual(voices.get_voices(), 2)
        self.assertEqual(voices.search([('voice_id', '=', 'qa_voice_1')]), linked)
        self.client.pages.return_value = [{'voice_id': 'qa_voice_1', 'name': 'New name'}]
        self.assertEqual(voices.get_voices(), 1)
        self.assertEqual(linked.name, 'New name')
        self.assertFalse(voices.search([('voice_id', '=', 'qa_voice_2')]).available)
        with self.assertRaises(AccessError):
            linked.write({'name': 'Manual override'})
        reader = new_test_user(self.env, login='el_voice_reader', groups='connect.group_user')
        with self.assertRaises(AccessError):
            voices.with_user(reader).get_voices()

    def test_dictionary_update_is_explicit_and_preserves_remote_locators(self):
        catalog = self.env['connect.elevenlabs_model']
        first, second = catalog.create([
            {'kind': 'dictionary', 'remote_id': key, 'name': key, 'version_id': 'latest'}
            for key in ('names', 'terms')])
        locators = [{'pronunciation_dictionary_id': 'external', 'version_id': None},
                    {'pronunciation_dictionary_id': 'names', 'version_id': 'original'}]
        self.remote['conversation_config']['tts']['pronunciation_dictionary_locators'] = locators
        agent = self._import()
        self.assertEqual(agent.dictionary_ids, first)
        first.version_id = 'next'
        agent.action_review()
        self.assertFalse(agent.review_token)
        agent.dictionary_ids = [Command.link(second.id)]
        agent.action_review()
        agent.update_elevenlabs_agent()
        expected = locators + [{'pronunciation_dictionary_id': 'terms', 'version_id': 'latest'}]
        self.assertEqual(self.writes, [{'conversation_config': {'tts': {
            'pronunciation_dictionary_locators': expected}}}])
        agent.action_refresh_dictionary_versions()
        agent.action_review()
        self.assertIn('next', agent.review)
        agent.update_elevenlabs_agent()
        published = self.writes[-1]['conversation_config']['tts']['pronunciation_dictionary_locators']
        self.assertEqual(published[0], locators[0])
        self.assertEqual(published[1]['version_id'], 'next')
        first.version_id = 'new local'
        agent.action_refresh_dictionary_versions()
        self.remote['conversation_config']['tts']['pronunciation_dictionary_locators'][1]['version_id'] = 'edited'
        agent.action_review()
        self.assertIn('Conflict', agent.review)
        self.assertFalse(agent.review_token)

    def test_remote_locales_and_withheld_fields(self):
        lang = self.env['res.lang']._activate_lang('fr_FR')
        self.remote['conversation_config']['language_presets'] = {
            'fr': {'overrides': {'agent': {'first_message': 'Bienvenue'}, 'tts': {'voice_id': 'other_voice'}}},
            'xx': {'overrides': {'agent': {'first_message': 'Other'}}},
        }
        agent = self._import()
        self.assertIn(lang, agent.additional_languages)
        self.assertEqual(agent.with_context(lang='fr_FR').first_message, 'Bienvenue')
        self.assertEqual(agent.with_context(lang='en_US').first_message, 'Welcome')
        self.remote['conversation_config']['agent']['first_message'] = {'withheld': True}
        self.remote['conversation_config']['tts']['voice_id'] = {'withheld': True}
        self.remote['conversation_config']['asr'] = {'user_input_audio_format': 'new_format'}
        self.assertEqual(agent, self._import())
        self.assertEqual(agent.voice.voice_id, 'remote_voice')
        self.assertEqual(agent.with_context(lang='en_US').first_message, 'Welcome')
        agent.with_context(lang='fr_FR').first_message = 'Bonjour'
        self.remote['conversation_config']['language_presets']['xx']['overrides']['agent']['first_message'] = 'New'
        agent.action_review()
        agent.update_elevenlabs_agent()
        self.assertEqual(self.writes, [{'conversation_config': {'language_presets': {
            'fr': {'overrides': {'agent': {'first_message': 'Bonjour'}, 'tts': {'voice_id': 'other_voice'}}},
            'xx': {'overrides': {'agent': {'first_message': 'New'}}}}}}])

    def test_removing_language_checks_remote_overrides_and_omits_only_that_locale(self):
        self.env['res.lang']._activate_lang('fr_FR')
        other = {'overrides': {'agent': {'first_message': 'Other'}}}
        self.remote['conversation_config']['language_presets'] = {
            'fr': {'overrides': {'agent': {'first_message': 'Bienvenue'}}}, 'xx': other}
        agent = self._import()
        agent.additional_languages = [Command.clear()]
        self.remote['conversation_config']['language_presets']['fr']['overrides']['tts'] = {'voice_id': 'new_voice'}
        agent.action_review()
        self.assertIn('Conflict', agent.review)
        self.assertFalse(agent.review_token)
        agent.action_reload_agent()
        agent.additional_languages = [Command.clear()]
        agent.action_review()
        self.assertIn('Remove · conversation_config.language_presets.fr', agent.review)
        agent.update_elevenlabs_agent()
        self.assertEqual(self.writes, [{'conversation_config': {'language_presets': {'xx': other}}}])
        self.assertEqual(self.remote['conversation_config']['language_presets'], {'xx': other})

    def test_placeholder_changes_keep_provider_values_and_clear_removed_keys(self):
        profile = self.remote['conversation_config']['agent']
        profile['prompt']['prompt'] = 'Hello {{name}} {{old}}'
        profile['dynamic_variables'] = {
            'dynamic_variable_placeholders': {'name': 'Customer', 'old': 'Old', 'extra': 'Keep'}}
        agent = self._import()
        agent.prompt = 'Hi {{name}} {{new}}'
        agent.advanced_config = json.dumps({'conversation_config': {'agent': {
            'dynamic_variables': {'dynamic_variable_placeholders': {'new': 'Local'}}}}})
        agent.action_review()
        agent.update_elevenlabs_agent()
        placeholders = self.writes[0]['conversation_config']['agent']['dynamic_variables']
        self.assertEqual(placeholders['dynamic_variable_placeholders'],
                         {'name': 'Customer', 'extra': 'Keep', 'new': 'Local'})

    def test_review_includes_full_prompt_and_system_tool_removal(self):
        self.remote['conversation_config']['agent']['prompt']['built_in_tools'] = {
            'language_detection': {'type': 'system', 'name': 'language_detection'}}
        agent = self._import()
        self.assertIn('language_detection', agent.tools.mapped('name'))
        agent.prompt = 'one ' * 300 + 'approved final sentence'
        agent.tools = [Command.clear()]
        agent.action_review()
        self.assertIn('approved final sentence', agent.review)
        self.assertIn('Remove · conversation_config.agent.prompt.built_in_tools.language_detection', agent.review)

    def test_advanced_json_cannot_replace_validated_agent_fields(self):
        agent = self._import()
        for config in ({'agent': None}, {'agent': {'prompt': {'llm': 'unknown'}}},
                       {'tts': {'voice_id': 'other'}}, {'agent': {'prompt': {'tool_ids': []}}},
                       {'conversation': {'dtmf_input_settings': {}}}, {'agent': {'prompt': {'knowledge_base': []}}}):
            agent.advanced_config = json.dumps({'conversation_config': config})
            with self.assertRaises(ValidationError):
                agent.action_review()
        agent.advanced_config = json.dumps({'conversation_config': {
            'agent': {'prompt': {'reasoning_effort': 'low'}}}})
        agent.action_review()
        self.assertIn('reasoning_effort', agent.review)
        self.assertFalse(self.writes)

    def test_primary_language_uses_the_conversational_speech_model_rules(self):
        voice = self.env['connect.elevenlabs_voice'].create({'name': 'Stock', 'voice_id': 'stock'})
        agent = self.agents.create({'name': 'Voice agent', 'voice': voice.id})
        self.assertEqual(agent.model, 'eleven_v4_turbo')
        for language in ('en', 'ru'):
            agent.language = language
            for model, _label in agent._fields['model'].selection:
                with self.subTest(language=language, model=model):
                    agent.model = model
                    if (language == 'en' and model in ('eleven_flash_v2_5', 'eleven_turbo_v2_5')
                            or language == 'ru' and model in ('eleven_flash_v2', 'eleven_turbo_v2')):
                        agent.action_review()
                        with self.assertRaisesRegex(ValidationError, 'primary language'):
                            agent.update_elevenlabs_agent()
                    else:
                        agent._check_config(agent._local_config())
        self.client.request.assert_not_called()

    def test_flash_switches_for_presets_and_validates_partial_language_updates(self):
        catalog = self.env['connect.elevenlabs_model']
        for model, languages in [('eleven_flash_v2', 'en'), ('eleven_flash_v2_5', 'en, ru')]:
            catalog.create({'kind': 'tts', 'name': model, 'remote_id': model, 'languages': languages})
        self.remote['conversation_config']['tts']['model_id'] = 'eleven_flash_v2'
        agent = self._import()
        preset = {'overrides': {'agent': {'first_message': 'Welcome'}}}
        agent._check_config({'conversation_config': {'language_presets': {'ru': preset}}}, self.remote)
        with self.assertRaisesRegex(ValidationError, 'supporting all selected languages'):
            agent._check_config({'conversation_config': {'language_presets': {'fr': preset}}}, self.remote)
        agent.language = 'ru'
        agent.action_review()
        with self.assertRaisesRegex(ValidationError, 'Eleven Flash v2.5'):
            agent.update_elevenlabs_agent()
        self.assertFalse(self.writes)
        agent.model = 'eleven_flash_v2_5'
        agent.action_review()
        agent.update_elevenlabs_agent()
        self.assertEqual(self.writes, [{'conversation_config': {
            'agent': {'language': 'ru'}, 'tts': {'model_id': 'eleven_flash_v2_5'}}}])

    def test_models_checked_against_effective_remote_configuration(self):
        agent = self._import()
        model = self.env['connect.elevenlabs_model']
        primary = model.create({'kind': 'llm', 'name': 'Language', 'remote_id': agent.llm, 'max_tokens': 100})
        model.create({'kind': 'tts', 'name': 'Speech', 'remote_id': agent.model, 'languages': 'en, de'})
        for values in ({'max_tokens': 101}, {'language': 'fr'}, {'llm': 'missing'}, {'fallback_llm': primary.id}):
            agent.write(values)
            agent.action_review()
            with self.assertRaises(ValidationError):
                agent.update_elevenlabs_agent()
            agent.write({'max_tokens': -1, 'language': 'en', 'llm': primary.remote_id, 'fallback_llm': False})
        primary.deprecated = True
        agent.language = 'de'
        agent.action_review()
        agent.update_elevenlabs_agent()
        self.assertEqual(self.writes, [{'conversation_config': {'agent': {'language': 'de'}}}])

    def test_create_keeps_the_remote_id_when_the_follow_up_read_is_incomplete(self):
        agent = self.agents.create({'name': 'New agent', 'text_only': True})
        agent.action_review()
        self.client.request.side_effect = [
            {'agent_id': 'agent_kept'}, {'agent_id': 'agent_kept', 'conversation_config': {'withheld': True}}]
        agent.update_elevenlabs_agent()
        # Losing the ID here would create a second remote agent on the next publication.
        self.assertEqual(agent.agent_uid, 'agent_kept')
        self.assertTrue(self.settings._elevenlabs_owned('agent', 'agent_kept'))
        self.assertEqual(agent.baseline['local'], agent._local_config())
        self.assertEqual(self.client.request.call_count, 2)

    def test_import_skips_an_incomplete_draft_and_loads_the_rest(self):
        draft = self._import()
        draft.write({'memory_mode': 'enable', 'zero_retention': True})
        with self.assertRaises(ValidationError):
            draft._local_config()
        self.client.request.side_effect = lambda operation, path=None, **kw: dict(
            deepcopy(self.remote), agent_id=path['agent_id'])
        self.assertEqual(self.agents._import_agents(self.client, ['agent_remote', 'agent_second']), (1, 1))
        self.assertTrue(self.agents.search([('agent_uid', '=', 'agent_second')]))
        self.assertEqual(draft.memory_mode, 'enable')

    def test_transfer_rules_are_imported_and_validated(self):
        target = self.agents.create({'name': 'Target', 'agent_uid': 'agent_target'})
        self.remote['conversation_config']['agent']['prompt']['built_in_tools'] = {'transfer_to_agent': {
            'type': 'system', 'name': 'transfer_to_agent', 'params': {
                'system_tool_type': 'transfer_to_agent',
                'transfers': [{'agent_id': 'agent_target', 'condition': 'Billing'},
                              {'agent_id': 'unknown', 'condition': 'Other'}]}}}
        agent = self._import()
        self.assertEqual(agent.transfer_to_agent.transfer_to_agent, target)
        self.assertEqual(agent.transfer_to_agent.condition, 'Billing')
        draft = self.agents.create({'name': 'Draft'})
        agent.transfer_to_agent = [Command.create({'transfer_to_agent': draft.id, 'condition': 'Draft'})]
        agent.action_review()
        with self.assertRaisesRegex(ValidationError, 'transfer target'):
            agent.update_elevenlabs_agent()
        self.assertFalse(self.writes)

    def test_cleared_settings_use_values_accepted_by_the_api(self):
        def config(prompt, **values):
            return dict({'conversation_config': {'agent': {'prompt': prompt}}}, **values)
        override = {'preference': 'override', 'order': ['other']}
        before = config({'llm': 'a', 'backup_llm_config': override},
                        platform_settings={'overrides': {'webhook': True}})
        before['conversation_config'].update(tts={'voice_id': 'v'}, conversation={'text_only': True})
        after = config({'llm': 'a'})
        after['conversation_config']['conversation'] = {'text_only': True}
        patch_, _report, conflicts = compare(snapshot(before, before), after, before)
        self.assertFalse(conflicts)
        self.assertEqual(patch_, {
            'conversation_config': {'agent': {'prompt': {'backup_llm_config': {'preference': 'default'}}}},
            'platform_settings': {'overrides': {'webhook': False}}})

    def test_removed_switch_returns_to_the_provider_default(self):
        def privacy(**values):
            return {'platform_settings': {'privacy': values}}
        for before, expected in ((privacy(record_voice=True), {}),
                                 (privacy(record_voice=False), privacy(record_voice=True)),
                                 (privacy(delete_audio=True), privacy(delete_audio=False))):
            patch_, _report, conflicts = compare(snapshot(before, before), privacy(), before)
            self.assertEqual((patch_, conflicts), (expected, []))

    def test_setting_removed_from_a_language_preset_is_inherited_again(self):
        def presets(**overrides):
            return {'conversation_config': {'language_presets': {'fr': {
                'overrides': {'agent': {'first_message': 'Bonjour'}, **overrides}}}}}
        after = presets(conversation={})
        for value in (True, False, ['value']):
            before = presets(conversation={'setting': value})
            patch_, _report, conflicts = compare(snapshot(before, before), after, before)
            self.assertEqual((patch_, conflicts), (after, []))

    def test_clearing_the_voice_of_a_speaking_agent_is_rejected(self):
        agent = self._import()
        agent.voice = False
        agent.action_review()
        with self.assertRaisesRegex(ValidationError, 'available voice'):
            agent.update_elevenlabs_agent()
        self.assertFalse(self.writes)

    def test_transfer_rules_find_agents_imported_later(self):
        first = deepcopy(self.remote)
        first['conversation_config']['agent']['prompt']['built_in_tools'] = {'transfer_to_agent': {
            'params': {'transfers': [{'agent_id': 'agent_later', 'condition': 'Billing'}]}}}
        self.client.request.side_effect = lambda operation, path=None, **kw: deepcopy(
            first if path['agent_id'] == 'agent_remote' else dict(self.remote, agent_id=path['agent_id']))
        self.assertEqual(self.agents._import_agents(self.client, ['agent_remote', 'agent_later']), (2, 0))
        agent = self.agents.search([('agent_uid', '=', 'agent_remote')])
        self.assertEqual(agent.transfer_to_agent.transfer_to_agent.agent_uid, 'agent_later')

    def test_review_survives_a_setting_reshaped_between_an_object_and_a_plain_value(self):
        def settings(avatar):
            return {'platform_settings': {'widget': {'avatar': avatar}}}
        nested, plain = settings({'type': 'orb'}), settings('image')
        patch_, report, conflicts = compare(snapshot(plain, plain), nested, plain)
        self.assertEqual((patch_, conflicts), (nested, []))
        # An independent remote edit of the replaced value needs a decision.
        for live in (settings('other'), {'platform_settings': {'widget': {}}}):
            _patch, report, conflicts = compare(snapshot(plain, plain), nested, live)
            self.assertEqual(conflicts, ['platform_settings.widget.avatar'])
            self.assertIn('Conflict', report)
        # The same object set remotely is already the wanted value.
        self.assertEqual(compare(snapshot(plain, plain), nested, nested)[::2], ({}, []))
        patch_, report, conflicts = compare(snapshot(nested, nested), plain, nested)
        self.assertEqual(patch_, plain)
        # Replacing a whole remote object is shown for an explicit decision.
        self.assertEqual(conflicts, ['platform_settings.widget.avatar'])
        self.assertIn('Conflict', report)

    def test_greeting_edited_in_another_interface_language_is_published(self):
        self.env['res.lang']._activate_lang('fr_FR')
        french = self.agents.with_context(lang='fr_FR')
        self.assertEqual(french._import_agents(self.client, []), (1, 0))
        agent = french.search([('agent_uid', '=', 'agent_remote')])
        self.assertEqual(agent.first_message, 'Welcome')
        agent.first_message = 'Bonjour'
        self.assertEqual(agent.with_context(lang='en_US').first_message, 'Bonjour')
        agent.action_review()
        agent.update_elevenlabs_agent()
        self.assertEqual(self.writes, [{'conversation_config': {'agent': {'first_message': 'Bonjour'}}}])
        agent.with_context(lang='en_US').first_message = 'Hello'
        self.assertEqual(agent.first_message, 'Hello')

    def test_translation_dialog_keeps_the_edited_greeting(self):
        self.env['res.lang']._activate_lang('fr_FR')
        german = self.env['res.lang']._activate_lang('de_DE')
        agent = self._import().with_context(lang='fr_FR')
        agent.additional_languages = german

        def greetings():
            return [agent.with_context(lang=code).first_message for code in ('en_US', 'fr_FR', 'de_DE')]

        # Odoo 20 writes the edited languages as one dictionary.
        agent.update_field_translations('first_message', {'fr_FR': 'Bonjour', 'de_DE': 'Hallo'})
        self.assertEqual(greetings(), ['Bonjour', 'Bonjour', 'Hallo'])
        agent.update_field_translations('first_message', {'de_DE': 'Guten Tag'})
        self.assertEqual(greetings(), ['Bonjour', 'Bonjour', 'Guten Tag'])
        agent.update_field_translations('first_message', {'en_US': 'Hello'})
        self.assertEqual(greetings(), ['Hello', 'Hello', 'Guten Tag'])
        # Resetting a language writes the complete stored value instead.
        agent.update_field_translations('first_message', {'fr_FR': 'Salut', 'de_DE': False})
        self.assertEqual(greetings(), ['Salut', 'Salut', 'Salut'])

    def test_presets_use_provider_language_codes(self):
        norwegian = self.env['res.lang']._activate_lang('nb_NO')
        self.remote['conversation_config']['language_presets'] = {
            'no': {'overrides': {'agent': {'first_message': 'Velkommen'}}}}
        agent = self._import()
        self.assertEqual(agent.additional_languages, norwegian)
        self.assertEqual(list(agent._build_conversational_config()['language_presets']), ['no'])
        self.assertEqual([language_code(code) for code in ('pt_BR', 'pt_PT', 'sr@latin', 'es_419', 'tl_PH')],
                         ['pt-br', 'pt', 'sr', 'es', 'tl'])

    def test_review_accepts_a_draft_which_already_matches_the_remote_agent(self):
        doc = self.env['connect.elevenlabs_knowledge'].create({
            'name': 'Notes', 'knowledge_id': 'doc1', 'state': 'active', 'document_type': 'text'})
        self.remote['conversation_config']['agent']['prompt']['knowledge_base'] = [
            {'type': 'text', 'name': 'Notes', 'id': 'doc1'}]
        agent = self._import()
        doc.name = 'Renamed'
        self.remote['conversation_config']['agent']['first_message'] = 'Remote edit'
        self.assertNotEqual(agent._local_config(), agent.baseline['local'])
        agent.action_review()
        self.assertFalse(agent.review_token)
        self.assertEqual(agent._local_config(), agent.baseline['local'])
        # The unseen remote edit still needs a decision.
        agent.first_message = 'Local edit'
        agent.action_review()
        self.assertIn('Conflict', agent.review)

    def test_procedure_changes_send_the_complete_map(self):
        def ref(uid, version):
            return {'procedure_id': uid, 'version_id': version}

        remote = {'procedures': {
            'refund': dict(ref('refund', 'v1'), name='Refund', trigger='refund'),
            'return': dict(ref('return', 'v1'), name='Return', trigger='return')}}
        baseline = snapshot({}, remote)
        # The API removes every procedure that is absent from the request.
        local = {'procedures': {'claim': ref('claim', 'v1')}}
        patch_, _report, conflicts = compare(baseline, local, remote)
        self.assertFalse(conflicts)
        self.assertEqual(patch_, {'procedures': {
            'refund': ref('refund', 'v1'), 'return': ref('return', 'v1'), 'claim': ref('claim', 'v1')}})
        self.assertEqual(merge(remote, patch_)['procedures'], patch_['procedures'])

        remote = merge(remote, patch_)
        baseline = snapshot(local, remote)
        patch_, _report, _conflicts = compare(baseline, {'procedures': {'claim': ref('claim', 'v2')}}, remote)
        self.assertEqual(patch_['procedures']['claim'], ref('claim', 'v2'))
        self.assertEqual(patch_['procedures'].keys(), {'refund', 'return', 'claim'})
        patch_, report, conflicts = compare(baseline, {}, remote)
        self.assertFalse(conflicts)
        self.assertIn('Remove · procedures.claim', report)
        self.assertEqual(patch_['procedures'].keys(), {'refund', 'return'})
        remote['procedures']['refund']['version_id'] = None
        with self.assertRaises(ValidationError):
            compare(baseline, {}, remote)

    def test_removed_advanced_list_is_cleared_without_null(self):
        local = {'conversation_config': {'asr': {'keywords': ['Oduist']}}}
        baseline = snapshot(local, local)
        self.assertEqual(compare(baseline, {'conversation_config': {'asr': {}}}, local)[0],
                         {'conversation_config': {'asr': {'keywords': []}}})

    def test_sip_number_deleted_or_detached_in_elevenlabs(self):
        agent = self._import()
        agent.write({'el_virtual_number_uid': 'gone', 'el_inbound_allowed_ips': '192.0.2.0/24'})
        calls = []
        number = {'assigned_agent': {'agent_id': 'agent_remote'}}

        def request(operation, path=None, query=None, body=None, **kw):
            calls.append(operation)
            if operation == 'get_phone_number_route':
                if path['phone_number_id'] == 'gone':
                    raise ProviderError(operation, 404)
                return number
            if operation == 'create_phone_number_route':
                return {'phone_number_id': 'new'}
            return deepcopy(self.remote)

        self.client.request.side_effect = request
        agent.action_register_sip()
        self.assertEqual(agent.el_virtual_number_uid, 'new')
        self.settings._elevenlabs_owned('agent', 'agent_remote', add=True)
        with self.assertRaises(ValidationError):
            agent.delete_elevenlabs_agent()
        self.assertNotIn('delete_agent_route', calls)
        number['assigned_agent'] = None
        agent.delete_elevenlabs_agent()
        self.assertEqual(calls[-1], 'delete_agent_route')
        self.assertFalse(agent.agent_uid)
