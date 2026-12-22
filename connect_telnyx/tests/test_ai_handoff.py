from unittest.mock import patch

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from ..models.settings import Settings
from .test_ai_assistant import TelnyxAssistantCommon


def step(key, parent='', condition='', kind='prompt', instructions='Confirm the request.', target=False):
    return (0, 0, dict(key=key, parent_key=parent, kind=kind, condition=condition,
                       instructions=instructions, specialist_id=target))


@tagged('post_install', '-at_install')
class TestTelnyxHandoff(TelnyxAssistantCommon):

    def setUp(self):
        super().setUp()
        self.assistant.write({'receptionist_mode': 'company', 'transfer_enabled': False})
        self.specialist = self.env['connect.telnyx.ai.specialist'].create({
            'name': 'Bike repairs', 'sid': 'specialist-1',
        })
        self.target = {
            'id': self.specialist.sid, 'version_id': 'approved-v1',
            'tools': [{'type': 'hangup'}], 'instructions': 'Remote prompt stays private',
        }
        binding = patch.object(type(self.env['connect.settings']), '_telnyx_check_binding', return_value=True)
        binding.start()
        self.addCleanup(binding.stop)
        provider = patch.object(Settings, '_telnyx_api_request')
        self.http = provider.start()
        self.addCleanup(provider.stop)

    def _approve(self):
        self.http.side_effect = [{'data': self.target}, None]
        self.specialist.action_verify()
        self.http.reset_mock()
        self.assertEqual(self.specialist.version_id, 'approved-v1')
        self.assertNotIn('Remote prompt', str(self.specialist.read()))

    def test_company_handoff_preserves_human_and_existing_portal_configuration(self):
        self._approve()
        self.assistant.write({'specialist_ids': [(4, self.specialist.id)], 'handoff_voice_mode': 'distinct'})
        payload = self.assistant._remote_payload()
        self.assertNotIn('conversation_flow', payload)
        self.assertNotIn('delegation_settings', payload)
        self.assertEqual([x['handoff'] for x in payload['tools'] if x['type'] == 'handoff'], [{
            'voice_mode': 'distinct', 'ai_assistants': [{'name': 'Bike repairs', 'id': 'specialist-1'}],
        }])
        self.assertIn('register_call_request', str(payload['tools']))
        with self.assertRaises(UserError):
            self.specialist.sid = 'another'
        with self.assertRaises(UserError):
            self.specialist.unlink()
        with self.assertRaises(ValidationError):
            self.assistant.receptionist_mode = 'personal'

    def test_rejects_unverified_targets_and_forged_review(self):
        with self.assertRaises(AccessError):
            self.specialist.version_id = 'fake'
        with self.assertRaises(ValidationError):
            self.assistant.specialist_ids = self.specialist
        for changes in [{'tools': [{'type': 'handoff'}]}, {'tools': [{'type': 'webhook'}]},
                        {'websocket_settings': {'enabled': True}}, {'mcp_servers': [{'id': 'x'}]},
                        {'conversation_flow': {'nodes': [1]}}, {'id': 'wrong'}]:
            self.http.side_effect = [dict(self.target, **changes)]
            with self.assertRaises(ValidationError):
                self.specialist.action_verify()
        self.http.side_effect = [self.target, {'rules': []}]
        with self.assertRaises(ValidationError):
            self.specialist.action_verify()
        self.assertFalse(self.specialist.version_id)

    def test_version_drift_blocks_writes_and_single_check_uses_no_webhook(self):
        self._approve()
        self.assistant.specialist_ids = self.specialist
        self.http.side_effect = [dict(self.target, version_id='v2'), None]
        with self.assertRaises(UserError):
            self.assistant._update_remote()
        self.assertEqual(self.http.call_args_list[0].kwargs['params'], {'fetch_dynamic_variables_from_webhook': 'false'})
        self.assertEqual([c.args[0] for c in self.http.call_args_list], ['GET', 'GET'])

    def test_specialist_reports_categories_without_provider_data(self):
        remote = dict(self.target, dynamic_variables_webhook_url='https://private.example.test/PRIVATE',
                      insight_settings={'insight_group_id': 'PRIVATE'},
                      telephony_settings={'recording_settings': {'enabled': True}},
                      observability_settings={'status': 'enabled', 'secret_key_ref': 'PRIVATE'})
        self.http.return_value = remote
        with self.assertRaises(ValidationError) as err:
            self.specialist.action_verify()
        for reason in ('Dynamic variables webhook', 'Call recording', 'Conversation insights', 'External observability'):
            self.assertIn(reason, str(err.exception))
        self.assertNotIn('PRIVATE', str(err.exception))
        self.assertNotIn('Remote prompt', str(err.exception))
        self.assertFalse(self.specialist.verified_at)
        self.http.assert_called_once()

    def test_external_fallback_and_conversation_exports_disqualify_specialist(self):
        for changes in (
                {'fallback_config': {'external_llm': {'url': 'PRIVATE'}}},
                {'telephony_settings': {'send_message_history_updates': True}},
                {'telephony_settings': {'conversation_ended_full_history': True}},
                {'telephony_settings': {'send_conversation_message_events': True}},
                {'telephony_settings': {'fallback_destination': 'PRIVATE'}},
                {'observability_settings': {'status': 'enabled'}},
                {'observability_settings': []}, {'telephony_settings': {'recording_settings': []}}):
            self.http.return_value = dict(self.target, **changes)
            with self.assertRaises(ValidationError) as err:
                self.specialist.action_verify()
            self.assertNotIn('PRIVATE', str(err.exception))
        self.target.update(observability_settings={'status': 'disabled'},
                           telephony_settings={'recording_settings': {'enabled': False}})
        self._approve()

    def test_dialogue_graph_round_trip_and_clear(self):
        self._approve()
        self.assistant.write({'dialogue_policy': 'steps', 'specialist_ids': [(4, self.specialist.id)],
                              'dialogue_step_ids': [
                                  step('hello', kind='speak', instructions='Welcome to the workshop.'),
                                  step('intent', 'hello'),
                                  step('sales', 'intent', 'The caller needs a quote.'),
                                  step('service', 'intent', 'The caller wants a repair.', 'specialist',
                                       target=self.specialist.id),
                              ]})
        self.http.side_effect = [self.target, None, {'data': {'id': self.assistant.sid, 'version_id': 'front-v4'}}]
        self.assistant._update_remote()
        payload = self.http.call_args.kwargs['payload']
        flow = payload['conversation_flow']
        self.assertEqual(flow['start_node_id'], 'hello')
        self.assertEqual(len(flow['nodes']), 3)
        self.assertEqual(flow['nodes'][0]['message'], 'Welcome to the workshop.')
        self.assertEqual(flow['nodes'][1]['instructions_mode'], 'append')
        self.assertEqual(flow['edges'][0]['condition'], {'type': 'default'})
        self.assertEqual(flow['edges'][2]['target'], {
            'type': 'assistant', 'voice_mode': 'unified', 'assistant_id': 'specialist-1'})
        self.assertEqual(flow['edges'][1]['condition']['type'], 'llm')
        self.assertFalse(any(t['type'] == 'handoff' for t in payload['tools']))
        self.assertEqual(self.assistant.version_id, 'front-v4')
        self.assertEqual(self.assistant._remote_payload()['conversation_flow'], flow)
        self.assistant.dialogue_policy = 'clear'
        self.assertIsNone(self.assistant._remote_payload()['conversation_flow'])

    def test_graph_requires_reachable_steps_and_unique_branches(self):
        for commands in [
            [], [step('a'), step('b')], [step('a'), step('a', 'a', 'repeat')],
            [step('a'), step('b', 'c', 'listen'), step('c', 'b', 'repeat')],
            [step('a'), step('b', 'a')], [step('a', kind='speak')],
            [step('a'), step('b', 'a', 'topic'), step('c', 'a', 'Topic')],
        ]:
            with self.assertRaises(ValidationError):
                self.assistant.write({'dialogue_policy': 'steps', 'dialogue_step_ids': commands})

    def test_explicit_background_model_and_silent_result(self):
        with self.assertRaises(ValidationError):
            self.assistant.delegation_policy = 'enabled'
        self.assistant.write({'delegation_policy': 'enabled', 'delegation_model': 'openai/gpt-4o',
                              'delegation_instructions': 'Verify the order.', 'speak_delegation': False})
        self.assertEqual(self.assistant._remote_payload()['delegation_settings'], {
            'enabled': True, 'mode': 'telnyx', 'model': 'openai/gpt-4o',
            'instructions': 'Verify the order.', 'speak_results': False})
        self.assistant.delegation_policy = 'disabled'
        self.assertEqual(self.assistant._remote_payload()['delegation_settings'], {'enabled': False})

    def test_admin_only(self):
        employee = self._create_connect_user('handoff-user').user
        self._grant_group(employee, 'connect.group_user')
        with self.assertRaises(AccessError):
            self.specialist.with_user(employee).action_verify()
        with self.assertRaises(AccessError):
            self.assistant.with_user(employee).read(['delegation_model'])
        with self.assertRaises(AccessError):
            self.env['connect.telnyx.ai.step'].with_user(employee).search([])
        self.http.assert_not_called()
