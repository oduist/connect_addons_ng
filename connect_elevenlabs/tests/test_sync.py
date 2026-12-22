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
