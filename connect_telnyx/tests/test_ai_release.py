from unittest.mock import patch

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from ..models.settings import Settings
from .test_ai_assistant import TelnyxAssistantCommon


@tagged('post_install', '-at_install')
class TestTelnyxReleases(TelnyxAssistantCommon):

    def setUp(self):
        super().setUp()
        binding = patch.object(type(self.env['connect.settings']), '_telnyx_check_binding', return_value=True)
        binding.start()
        self.addCleanup(binding.stop)
        self.catalog = {'data': [{
            'id': self.assistant.sid, 'version_id': 'candidate', 'version_name': 'Reception v2',
            'model': 'assistant-model', 'voice_settings': {'voice': 'voice-1'},
            'tools': [{'private_header': 'do-not-keep'}],
        }]}
        with patch.object(Settings, '_telnyx_api_request', return_value=self.catalog):
            self.assistant.action_refresh_versions()
        self.version = self.env['connect.telnyx.ai.version'].search([('assistant_id', '=', self.assistant.id)])
        self.test = self.env['connect.telnyx.ai.test'].create({
            'name': 'Greeting', 'version_id': self.version.id, 'scenario': 'Ask for opening hours.',
            'criterion': 'Gives the opening hours.',
        })
        self.template = {'test_id': 'test-1', 'destination': self.assistant.sid,
                         'telnyx_conversation_channel': 'web_chat'}
        self.run = {'test_id': 'test-1', 'run_id': 'run-1', 'status': 'running'}
        self.rules = [{'match': [], 'serve': {'rollout': [{'version_id': 'candidate', 'weight': 5}]}}]
        self.rollout = {'assistant_id': self.assistant.sid, 'rules': self.rules, 'updated_at': 'revision-1'}

    def _start(self):
        with patch.object(Settings, '_telnyx_api_request', side_effect=[
                self.catalog, self.template, self.run]) as req:
            self.test.action_run()
        self.assertEqual(self.test.state, 'running')
        self.assertEqual(req.call_args_list[1].kwargs['payload']['destination'], self.assistant.sid)
        self.assertEqual(req.call_args_list[1].kwargs['payload']['telnyx_conversation_channel'], 'web_chat')
        self.assertEqual(req.call_args.kwargs['payload'], {'destination_version_id': 'candidate'})
        self.assertNotEqual(req.call_args.kwargs['idempotency_key'],
                            req.call_args_list[1].kwargs['idempotency_key'])

    def _pass(self):
        self._start()
        result = dict(self.run, status='passed', conversation_history='do-not-keep',
                      detail_status=[{'name': 'Expected outcome', 'status': 'passed'}])
        with patch.object(Settings, '_telnyx_api_request', return_value={'data': result}):
            self.test.action_refresh_run()
        self.assertEqual(self.test.evaluation, 'Expected outcome — passed')

    def test_catalog_refresh_is_minimal_and_archives_missing(self):
        self.assertEqual(self.version.voice, 'voice-1')
        self.assertNotIn('do-not-keep', str(self.version.read()))
        with patch.object(Settings, '_telnyx_api_request', side_effect=[{'data': []}, self.catalog]):
            self.assistant.action_refresh_versions()
            self.assertFalse(self.version.active)
            with self.assertRaises(UserError):
                self.test.action_run()
            self.assistant.action_refresh_versions()
            self.assertTrue(self.version.active)
        with self.assertRaises(AccessError):
            self.version.sid = 'other'
        with patch.object(Settings, '_telnyx_api_request', return_value={'data': [{'id': 'wrong'}]}):
            with self.assertRaises(ValidationError):
                self.assistant.action_refresh_versions()

    def test_reject_stale_target_and_cross_run(self):
        with patch.object(Settings, '_telnyx_api_request', return_value={'data': []}) as provider:
            with self.assertRaises(UserError):
                self.test.action_run()
            provider.assert_called_once()
        self._start()
        with patch.object(Settings, '_telnyx_api_request', return_value=dict(self.run, run_id='other')):
            with self.assertRaises(ValidationError):
                self.test.action_refresh_run()
        self.assertEqual(self.test.state, 'running')
        with self.assertRaises(UserError):
            self.test.action_start_rollout()
        with self.assertRaises(UserError):
            self.test.action_run()
        with self.assertRaises(AccessError):
            self.test.scenario = 'Change the goal'
        with self.assertRaises(UserError):
            self.test.unlink()
        with self.assertRaises(UserError):
            self.assistant.unlink()

    def test_passed_rollout_keeps_foreign_deployments_intact(self):
        self._pass()
        with patch.object(Settings, '_telnyx_api_request', side_effect=[self.catalog, self.rollout]) as req:
            with self.assertRaises(UserError):
                self.test.action_start_rollout()
            self.assertTrue(all(c.args[0] == 'GET' for c in req.call_args_list))
        with patch.object(Settings, '_telnyx_api_request', side_effect=[self.catalog, None, self.rollout]) as req:
            self.test.action_start_rollout()
            self.assertEqual(req.call_args.kwargs['payload'], {'rules': self.rules})
        with self.assertRaises(AccessError):
            self.test.traffic = 50
        with patch.object(Settings, '_telnyx_api_request', return_value=dict(self.rollout, updated_at='other')) as req:
            with self.assertRaises(UserError):
                self.test.action_stop_rollout()
            req.assert_called_once()
        with patch.object(Settings, '_telnyx_api_request', side_effect=[self.rollout, {}]) as req:
            self.test.action_stop_rollout()
            self.assertEqual(req.call_args.args[0], 'DELETE')
        self.assertFalse(self.test.deployment)
        duplicate = self.test.copy()
        self.assertEqual(duplicate.state, 'draft')
        self.assertFalse(duplicate.run_sid)
        self.assertNotEqual(duplicate.request_key, self.test.request_key)

    def test_admin_only_and_no_forged_results(self):
        employee = self._create_connect_user('release-user').user
        self._grant_group(employee, 'connect.group_user')
        for record in (self.test, self.version):
            with self.assertRaises(AccessError):
                record.with_user(employee).read(['name'])
        with self.assertRaises(AccessError):
            self.test.with_user(employee).action_run()
        with self.assertRaises(AccessError):
            self.test.state = 'passed'
        with self.assertRaises(AccessError):
            self.test.with_context(default_state='passed').copy()
        with self.assertRaises(ValidationError):
            self.test.traffic = 100

    def test_http_missing_is_explicit_and_never_treats_permission_as_absence(self):
        with patch('odoo.addons.connect_telnyx.models.settings.requests.request') as http:
            call = self.env['connect.settings']._telnyx_api_request
            http.return_value.status_code = 404
            http.return_value.json.return_value = {}
            self.assertIsNone(call('GET', 'ai/assistants/test/canary-deploys', allow_missing=True))
            with self.assertRaises(ValidationError):
                call('GET', 'ai/assistants/test/canary-deploys')
            http.return_value.status_code = 403
            with self.assertRaises(ValidationError):
                call('GET', 'ai/assistants/test/canary-deploys', allow_missing=True)
            http.return_value.status_code = 201
            call('POST', 'ai/assistants/tests', idempotency_key='sample')
            self.assertEqual(http.call_args.kwargs['headers']['Idempotency-Key'], 'sample')
