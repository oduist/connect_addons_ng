from copy import deepcopy
from unittest.mock import Mock, patch

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged

from ..api.changes import merge
from ..api.client import ProviderError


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
