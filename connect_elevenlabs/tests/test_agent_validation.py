# -*- coding: utf-8 -*-
from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('at_install', '-post_install')
class TestAgentValidation(TransactionCase):

    def test_speed_rejects_zero(self):
        agent = self.env['connect.elevenlabs_agent'].new({'speed': 0})
        with self.assertRaises(ValidationError):
            agent._check_speed()

    def test_stability_rejects_values_above_one(self):
        agent = self.env['connect.elevenlabs_agent'].new({
            'stability': 1.5,
            'temperature': 0.5,
        })

        with self.assertRaises(ValidationError):
            agent._check_stability()

    def test_similarity_boost_rejects_values_above_one(self):
        agent = self.env['connect.elevenlabs_agent'].new({
            'similarity_boost': 1.5,
        })

        with self.assertRaises(ValidationError):
            agent._check_similarity_boost()

    def test_prompt_versions_keep_the_original_and_edits_of_a_selected_version(self):
        agent = self.env['connect.elevenlabs_agent'].create({'name': 'Versions', 'prompt': 'First'})
        agent.prompt = 'Second'
        versions = agent.prompt_version_ids.sorted('id')
        self.assertEqual(versions.mapped('prompt'), ['First', 'Second'])
        agent.write({'active_prompt_version': versions[0].id, 'prompt': 'First'})
        self.assertEqual((agent.active_prompt_version, len(agent.prompt_version_ids)), (versions[0], 2))
        agent.write({'active_prompt_version': versions[1].id, 'prompt': 'Second, edited'})
        self.assertEqual(agent.active_prompt_version.prompt, 'Second, edited')
        self.assertEqual(versions[1].prompt, 'Second')
        self.assertFalse(agent.copy().active_prompt_version)

    def test_tool_copy_timeout_and_constant_value(self):
        tool = self.env['connect.elevenlabs_agent_tool'].create({
            'name': 'x' * 64, 'description': 'Lookup', 'response_timeout_secs': 60,
            'params': [(0, 0, {'name': 'limit', 'data_type': 'integer', 'value_type': 'constant_value',
                               'constant_value': 'many'})]})
        copies = tool.copy() | tool.copy()
        self.assertEqual(len(set(copies.mapped('name'))), 2)
        self.assertEqual(copies[0].params.name, 'limit')
        with self.assertRaises(ValidationError):
            tool.params._constant_schema()
        with self.assertRaises(ValidationError):
            tool.tool_type = 'client'
        tool.write({'url': 'https://example.com/lookup', 'method': 'GET', 'body_params_description': 'Filters'})
        tool.params.constant_value = '5'
        self.assertEqual(tool._compute_agent_tools_config()['api_schema']['query_params_schema'], {
            'properties': {'limit': {'type': 'integer', 'constant_value': 5}}, 'required': []})
        params = copies[0].params
        copies[0].unlink()
        self.assertFalse(params.exists())
