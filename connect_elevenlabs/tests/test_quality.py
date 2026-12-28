from unittest.mock import Mock, patch

from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged

from ..api.changes import merge
from ..api.client import ProviderError


@tagged('post_install', '-at_install')
class TestPublication(TransactionCase):
    def setUp(self):
        super().setUp()
        self.agent = self.env['connect.elevenlabs_agent'].sudo().create({
            'name': 'Reception', 'agent_uid': 'agent_q', 'text_only': True, 'required_tests': 't1'})
        self.remote = dict(self.agent._local_config(), branch_id='b1', version_id='v2', main_branch_id='main',
                           agent_id='agent_q', workflow={'edges': {}, 'nodes': {}})
        self.agent._save_baseline(self.agent._local_config(), self.remote)
        self.client = Mock()
        factory = patch.object(type(self.env['connect.settings']), '_elevenlabs_api', return_value=self.client)
        factory.start()
        self.addCleanup(factory.stop)
        self.client.request.side_effect = self._request
        self.test = {'id': 't1', 'type': 'llm', 'success_condition': 'Hello'}
        self.status = 'pending'
        self.actions = []
        self.version = dict(self.remote, version_id='v1', name='Older')

    def _request(self, operation, path=None, query=None, body=None, **kw):
        if operation == 'get_agent_route':
            return self.version if (query or {}).get('version_id') else self.remote
        if operation == 'get_agent_response_test_route':
            return self.test
        if operation == 'get_branches_route':
            return {'meta': {'total': 1, 'page': 1}, 'results': [{'id': 'main', 'current_live_percentage': 100}]}
        if operation in ('run_agent_test_suite_route', 'get_test_invocation_route'):
            if body:
                self.candidate = body['agent_config_override']
            return {'id': 'run1', 'agent_id': 'agent_q', 'test_runs': [
                {'test_id': 't1', 'status': self.status, 'credits_used': 3,
                 'condition_result': {'rationale': {'summary': 'Expected a greeting'}}}]}
        if operation in ('merge_preview_route', 'rebase_preview_route'):
            return dict(self.remote, source_tip_version_id='v2', target_tip_version_id='other', conflicts=[])
        self.actions.append((operation, body))
        if operation == 'patch_agent_settings_route':
            self.remote = merge(self.remote, body)
            return self.remote
        return {}

    def test_require_tests_and_preserve_unversioned_agents(self):
        self.remote.update(branch_id=None, version_id=None, main_branch_id=None)
        self.agent.action_reload_agent()
        self.agent.first_message = 'Good morning'
        self.agent.action_review()
        with self.assertRaises(ValidationError):
            self.agent.update_elevenlabs_agent()
        self.agent.action_run_tests()
        self.assertEqual(self.candidate['conversation_config']['agent']['first_message'], 'Good morning')
        self.status = 'failed'
        self.agent.test_runs.action_refresh()
        self.assertEqual(self.agent.test_runs.state, 'failed')
        self.assertIn('Expected a greeting', self.agent.test_runs.details)
        with self.assertRaises(ValidationError):
            self.agent.update_elevenlabs_agent()
        self.status = 'passed'
        self.agent.action_run_tests()
        self.test['success_condition'] = 'A new requirement'
        with self.assertRaises(ValidationError):
            self.agent.update_elevenlabs_agent()
        self.assertFalse(self.actions)
        self.agent.action_run_tests()
        self.agent.update_elevenlabs_agent()
        self.assertEqual(self.actions, [('patch_agent_settings_route', {
            'conversation_config': {'agent': {'first_message': 'Good morning'}}})])

    def test_detached_draft_with_required_tests_can_be_published_again(self):
        self.agent.action_detach_agent()
        self.agent.action_review()
        self.client.request.side_effect = lambda operation, *args, **kw: dict(self.remote, agent_id='agent_new')
        self.agent.update_elevenlabs_agent()
        self.assertEqual((self.agent.agent_uid, self.agent.required_tests), ('agent_new', 't1'))

    def test_test_options_require_the_expected_types(self):
        self.agent.write({'test_name': 'Greeting', 'test_message': 'Hello', 'test_success': 'Greets'})
        for options in ('{"chat_history": "x"}', '{"tool_call_parameters": [1]}'):
            self.agent.test_options = options
            with self.assertRaises(ValidationError):
                self.agent.action_create_test()
        self.assertFalse(self.actions)

    def test_simulation_cannot_use_live_tools(self):
        self.agent.name = 'Edited'
        self.agent.action_review()
        self.test.update(type='simulation', tool_mock_config={'mocking_strategy': 'selected'})
        with self.assertRaises(ValidationError):
            self.agent.action_run_tests()
        self.test['tool_mock_config'] = {'mocking_strategy': 'all', 'fallback_strategy': 'call_real_tool'}
        with self.assertRaises(ValidationError):
            self.agent.action_run_tests()
        self.test['tool_mock_config']['fallback_strategy'] = 'raise_error'
        self.agent.action_run_tests()
        self.assertEqual(self.agent.test_runs.state, 'pending')

    def test_remote_draft_omits_empty_nodes(self):
        self.agent.name = 'Edited'
        self.agent.action_review()
        self.agent.action_save_remote_draft()
        operation, payload = self.actions[-1]
        self.assertEqual(operation, 'create_agent_draft_route')
        self.assertEqual(payload['name'], 'Edited')
        self.assertNotIn('nodes', payload['workflow'])
        self.assertTrue(self.agent.review_token)
        with self.assertRaises(ValidationError):
            self.agent._override({'workflow': {'edges': {'edge': {'source': 'absent'}}}})
        self.actions.clear()
        self.agent.advanced_config = '{"procedures": {"proc": {"procedure_id": "proc", "version_id": "v1"}}}'
        self.agent.action_review()
        with self.assertRaisesRegex(ValidationError, 'procedures'):
            self.agent.action_save_remote_draft()
        self.assertFalse(self.actions)

    def test_removing_last_language_clears_the_draft_and_test_candidate(self):
        self.env['res.lang']._activate_lang('fr_FR')
        self.remote['conversation_config']['language_presets'] = {
            'fr': {'overrides': {'agent': {'first_message': 'Bienvenue'}}}}
        self.agent.action_reload_agent()
        self.assertTrue(self.agent.additional_languages)
        self.agent.additional_languages = False
        self.agent.action_review()
        self.agent.action_save_remote_draft()
        self.assertEqual(self.actions[-1][1]['conversation_config']['language_presets'], {})
        _, candidate, _, _ = self.agent._release_plan(self.client, 'publish')
        self.assertEqual(candidate['conversation_config']['language_presets'], {})

    def test_rollback_checks_tip_and_candidate(self):
        self.agent.write({'release_action': 'restore', 'restore_version': 'v1'})
        self.agent.action_preview_release()
        with self.assertRaises(ValidationError):
            self.agent.action_apply_release()
        self.status = 'passed'
        self.agent.action_run_tests()
        self.remote['version_id'] = 'v3'
        with self.assertRaises(ValidationError):
            self.agent.action_apply_release()
        self.remote['version_id'] = 'v2'
        self.agent.action_apply_release()
        self.assertEqual(self.actions, [('revert_branch_route', {'version_id': 'v1', 'expected_tip_version_id': 'v2'})])
        self.assertFalse(self.agent.baseline)

    def test_merge_and_split(self):
        self.agent.write({'release_action': 'merge', 'target_branch': 'main', 'required_tests': False})
        self.agent.action_preview_release()
        self.agent.action_apply_release()
        self.assertEqual(self.actions[-1], ('merge_branch_into_target', {
            'source_tip_id': 'v2', 'target_tip_id': 'other', 'force': False}))
        self.agent.write({'release_action': 'traffic', 'traffic_percentage': 25})
        self.agent.action_preview_release()
        self.agent.traffic_percentage = 80
        with self.assertRaises(ValidationError):
            self.agent.action_apply_release()
        self.agent.traffic_percentage = 25
        self.agent.action_apply_release()
        parts = self.actions[-1][1]['deployment_request']['requests']
        self.assertEqual([x['deployment_strategy']['traffic_percentage'] for x in parts], [25, 75])

    def test_ambiguous_test_request_is_not_resubmitted(self):
        self.agent.name = 'Timeout'
        self.agent.action_review()
        def request(operation, *args, **kwargs):
            if operation == 'run_agent_test_suite_route':
                raise ProviderError(operation)
            return self._request(operation, *args, **kwargs)
        self.client.request.side_effect = request
        self.agent.action_run_tests()
        self.assertEqual(self.agent.test_runs.state, 'unknown')
        with self.assertRaises(ValidationError):
            self.agent.action_run_tests()

        run = self.agent.test_runs
        self.client.pages.return_value = [{'id': 'foreign', 'name': run.invocation_name, 'agent_id': 'other'}]
        with self.assertRaises(ValidationError):
            run.action_find_invocation()
        self.client.pages.return_value = [
            {'id': 'correct', 'name': run.invocation_name, 'agent_id': self.agent.agent_uid}]
        self.client.request.side_effect = None
        self.client.request.return_value = {
            'id': 'correct', 'name': run.invocation_name, 'agent_id': self.agent.agent_uid, 'branch_id': 'b1',
            'test_runs': [{'test_id': 't1', 'status': 'passed'}],
        }
        run.action_find_invocation()
        self.assertEqual((run.invocation_id, run.state), ('correct', 'passed'))
        self.assertEqual(sum(call.args[0] == 'run_agent_test_suite_route'
                             for call in self.client.request.call_args_list), 1)

    def test_incomplete_invocation_cannot_unlock_release(self):
        self.agent.name = 'No ID'
        self.agent.action_review()
        self.client.request.side_effect = lambda operation, *args, **kw: (
            {} if operation == 'run_agent_test_suite_route' else self._request(operation, *args, **kw))
        self.agent.action_run_tests()
        run = self.agent.test_runs
        self.assertEqual(run.state, 'unknown')
        run.action_close_unknown()
        self.assertEqual(run.state, 'cancelled')
        with self.assertRaises(ValidationError):
            run.unlink()
        with self.assertRaises(ValidationError):
            self.agent.update_elevenlabs_agent()

    def test_rebase_pins_both_tips_and_requires_successful_tests(self):
        self.agent.write({'release_action': 'rebase', 'source_branch': 'main'})
        self.agent.action_preview_release()
        with self.assertRaises(ValidationError):
            self.agent.action_apply_release()
        self.status = 'passed'
        self.agent.action_run_tests()
        self.agent.action_apply_release()
        self.assertEqual(self.actions[-1], ('rebase_branch_route', {
            'branch_tip_id': 'v2', 'source_tip_id': 'other'}))
        self.client.request.assert_called_with(operation='rebase_branch_route',
                                               path={'branch_id': 'b1', 'agent_id': 'agent_q'},
                                               query={'source_branch_id': 'main'}, body=self.actions[-1][1])
        self.assertFalse(self.agent.baseline)

    def test_decline_moved_tip_when_preview_was_fetched(self):
        self.agent.write({'release_action': 'rebase', 'source_branch': 'main'})
        def raced(operation, *args, **kw):
            value = self._request(operation, *args, **kw)
            if operation == 'rebase_preview_route':
                value['source_tip_version_id'] = 'moved'
            return value
        self.client.request.side_effect = raced
        with self.assertRaises(ValidationError):
            self.agent.action_preview_release()
        self.assertFalse(self.actions)

    def test_branch_inventory_lists_branches_before_one_is_selected(self):
        self.agent.action_branches()
        self.assertEqual([name for name, body in self.actions], ['get_branch_route'])
        self.actions.clear()
        # A linked agent that was never reloaded has no branch to describe.
        self.agent.branch_id = False
        self.agent.action_branches()
        self.assertFalse(self.actions)
        self.assertIn('"main"', self.agent.branch_inventory)
