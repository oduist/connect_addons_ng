from unittest.mock import patch

from odoo import fields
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
        self.main = {'id': self.assistant.sid, 'version_id': 'main'}
        self.catalog = {'data': [{
            'id': self.assistant.sid, 'version_id': 'candidate', 'version_name': 'Reception v2',
            'model': 'assistant-model', 'voice_settings': {'voice': 'voice-1'},
            'tools': [{'private_header': 'do-not-keep'}],
        }, self.main]}
        with patch.object(Settings, '_telnyx_api_request', side_effect=[self.catalog, self.main]):
            self.assistant.action_refresh_versions()
        self.versions = self.env['connect.telnyx.ai.version'].search([('assistant_id', '=', self.assistant.id)])
        self.version = self.versions.filtered(lambda version: version.sid == 'candidate')
        self.test = self.env['connect.telnyx.ai.test'].create({
            'name': 'Greeting', 'version_id': self.version.id, 'scenario': 'Ask for opening hours.',
            'criterion': 'Gives the opening hours.',
        })
        self.template = dict(self.test._template_payload(), test_id='test-1')
        self.installation = self.env['connect.settings']._telnyx_installation_key()
        self.run = {'test_id': 'test-1', 'run_id': 'run-1', 'status': 'running'}
        self.rules = [{'match': [], 'serve': {'rollout': [{'version_id': 'candidate', 'weight': 5}]}}]
        self.rollout = {'assistant_id': self.assistant.sid, 'rules': self.rules, 'updated_at': 'revision-1'}

    def _reserve(self, req):
        # TransactionCase never commits. Run the callback stages explicitly.
        self.test.action_run()
        self.assertEqual(self.test.state, 'review')
        self.assertEqual([r.args[0] for r in req.call_args_list], ['GET'])
        return self.test._create_committed_template(self.test.request_key, self.installation)

    def _start(self):
        with patch.object(Settings, '_telnyx_api_request', side_effect=[
                self.catalog, self.template, self.template, self.catalog, self.run]) as req:
            sid = self._reserve(req)
            self.test._run_committed_template(self.test.request_key, self.installation, sid)
        self.assertEqual(self.test.state, 'running')
        self.assertEqual([r.args[0] for r in req.call_args_list], ['GET', 'POST', 'GET', 'GET', 'POST'])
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
        self.assertEqual(self.versions.mapped('sid'), ['candidate', 'main'])
        self.assertEqual(self.versions.filtered('is_main').sid, 'main')
        self.assertEqual(self.version.voice, 'voice-1')
        self.assertNotIn('do-not-keep', str(self.version.read()))
        with patch.object(Settings, '_telnyx_api_request', side_effect=[{'data': []}, self.catalog, self.main]):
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

    def test_partial_catalog_never_archives_the_candidate(self):
        for result in ({'data': [self.main], 'meta': {'total_pages': 2, 'total_results': 2}},
                       {'data': [self.main], 'meta': {'total_pages': 1, 'total_results': 2}},
                       {'data': [dict(self.main, errors=['pending'])]}):
            with patch.object(Settings, '_telnyx_api_request', return_value=result) as api:
                with self.assertRaises(ValidationError):
                    self.assistant.action_refresh_versions()
                api.assert_called_once()
            self.assertTrue(self.version.active)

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

    def test_stop_rollout_recovers_after_lost_response_on_same_account(self):
        self.env['connect.settings'].sudo().set_param('telnyx_account_sid', 'release-account')
        self._pass()
        with patch.object(Settings, '_telnyx_api_request', side_effect=[
                self.catalog, self.main, None, self.rollout, self.rollout, UserError('Lost response')]):
            self.test.action_start_rollout()
            with self.assertRaises(UserError):
                self.test.action_stop_rollout()
        original = self.test.request_key
        for account in ('other', 'release-account'):
            with patch.object(Settings, '_telnyx_api_request', side_effect=[
                    None, {'data': {'organization_id': account}}]) as request:
                if account == 'other':
                    with self.assertRaises(UserError):
                        self.test.action_stop_rollout()
                    self.assertTrue(self.test.deployment)
                else:
                    self.test.action_stop_rollout()
                    self.assertFalse(self.test.deployment)
                    self.assertNotEqual(original, self.test.request_key)
                self.assertTrue(request.call_args_list[0].kwargs['allow_missing'])
                self.assertEqual([c.args[0] for c in request.call_args_list], ['GET', 'GET'])

    def test_passed_rollout_keeps_foreign_deployments_intact(self):
        self._pass()
        with patch.object(Settings, '_telnyx_api_request', side_effect=[self.catalog, self.main, self.rollout]) as req:
            with self.assertRaises(UserError):
                self.test.action_start_rollout()
            self.assertTrue(all(c.args[0] == 'GET' for c in req.call_args_list))
        with patch.object(Settings, '_telnyx_api_request', side_effect=[
                self.catalog, self.main, None, self.rollout]) as req:
            self.test.action_start_rollout()
            self.assertEqual(req.call_args_list[1].kwargs['params'], {'fetch_dynamic_variables_from_webhook': 'false'})
            self.assertEqual(req.call_args.kwargs['payload'], {'rules': self.rules})
        with self.assertRaises(AccessError):
            self.test.traffic = 50
        with patch.object(Settings, '_telnyx_api_request', return_value=dict(self.rollout, updated_at='other')) as req:
            with self.assertRaises(UserError):
                self.test.action_stop_rollout()
            req.assert_called_once()
        original = self.test.deployment, self.test.request_key
        for error in ({'errors': ['refused']}, {'error': 'refused'}, {'data': {'error': 'refused'}}):
            with patch.object(Settings, '_telnyx_api_request', side_effect=[self.rollout, error]) as req:
                with self.assertRaises(ValidationError):
                    self.test.action_stop_rollout()
                self.assertEqual(req.call_args.args[0], 'DELETE')
            self.assertEqual((self.test.deployment, self.test.request_key), original)
        with patch.object(Settings, '_telnyx_api_request', side_effect=[self.rollout, {}]) as req:
            self.test.action_stop_rollout()
            self.assertEqual(req.call_args.args[0], 'DELETE')
        self.assertFalse(self.test.deployment)
        duplicate = self.test.copy()
        self.assertEqual(duplicate.state, 'draft')
        self.assertFalse(duplicate.run_sid)
        self.assertNotEqual(duplicate.request_key, self.test.request_key)

    def test_lost_template_receipt_never_starts_an_unidentified_run(self):
        with patch.object(Settings, '_telnyx_api_request', side_effect=[self.catalog, UserError('timeout')]) as req:
            # Only the template transaction rolls back. The reservation already committed.
            self.test.action_run()
            with self.assertRaises(UserError):
                self.test._create_committed_template(self.test.request_key, self.installation)
            self.assertFalse(self.test.test_sid)
            self.assertEqual(self.test.state, 'review')
            with self.assertRaises(AccessError):
                self.test.criterion = 'Different goal'
            with self.assertRaises(UserError):
                self.test.action_check_run_history()
            with self.assertRaises(UserError):
                self.test.action_run()
            with self.assertRaises(UserError):
                self.test.unlink()
            self.test.action_close_review()
            self.assertEqual(self.test.state, 'unverified')
            self.assertFalse(self.test._create_committed_template(self.test.request_key, self.installation))
            self.assertEqual([r.args[0] for r in req.call_args_list], ['GET', 'POST'])

    def test_lost_run_receipt_restores_only_a_unique_result_without_unlocking_traffic(self):
        with patch.object(Settings, '_telnyx_api_request', side_effect=[
                self.catalog, self.template, self.template, self.catalog, UserError('timeout')]) as req:
            sid = self._reserve(req)
            with self.assertRaises(UserError):
                self.test._run_committed_template(self.test.request_key, self.installation, sid)
        self.assertEqual(self.test.test_sid, 'test-1')
        self.assertEqual(self.test.state, 'review')
        meta = {'page_number': 1, 'total_pages': 1, 'total_results': 1}
        for info, rows in ((meta, []), (dict(meta, total_pages=2), [self.run]),
                           (dict(meta, total_results=2), [self.run]), (meta, [self.run, self.run]),
                           (meta, [dict(self.run, test_id='other')])):
            with patch.object(Settings, '_telnyx_api_request', side_effect=[
                    self.template, {'meta': info, 'data': rows}]) as check:
                with self.assertRaises(UserError):
                    self.test.action_check_run_history()
                self.assertTrue(all(c.args[0] == 'GET' for c in check.call_args_list))
        with patch.object(Settings, '_telnyx_api_request', side_effect=[
                self.template, {'meta': meta, 'data': [self.run]}, dict(self.run, status='passed')]) as check:
            self.test.action_check_run_history()
            self.assertTrue(self.test.history_only)
            self.test.action_refresh_run()
            self.assertEqual(self.test.state, 'passed')
            self.assertFalse(self.test.rollout_eligible)
            with self.assertRaises(UserError):
                self.test.action_start_rollout()
            self.assertTrue(all(c.args[0] == 'GET' for c in check.call_args_list))

    def test_template_and_version_rechecked_before_starting_a_paid_chat(self):
        with patch.object(Settings, '_telnyx_api_request', side_effect=[self.catalog, self.template]) as req:
            sid = self._reserve(req)
        key = self.test.request_key
        different = {'data': [dict(self.catalog['data'][0], tools=[])]}
        for changed in (dict(self.template, destination='other'), dict(self.template, description='different'),
                        dict(self.template, instructions='other'), dict(self.template, max_duration_seconds=500),
                        dict(self.template, telnyx_conversation_channel='phone_call'), self.template):
            with patch.object(Settings, '_telnyx_api_request', side_effect=[changed, different]) as check:
                with self.assertRaises(UserError):
                    self.test._run_committed_template(key, self.installation, sid)
                self.assertTrue(all(c.args[0] == 'GET' for c in check.call_args_list))
        with patch.object(Settings, '_telnyx_api_request') as check:
            self.test._run_committed_template(key, 'other-installation', sid)
            self.test._run_committed_template(key, self.installation, 'another-test')
            check.assert_not_called()
        self.assertNotIn('do-not-keep', str(self.test.read()))

    def test_candidate_changed_under_same_id_or_promoted_in_portal_cannot_take_traffic(self):
        self._pass()
        self.assertTrue(self.test.rollout_eligible)
        different = {'data': [dict(self.catalog['data'][0], model='new-model'), self.main]}
        for replies in ([different], [self.catalog, self.catalog['data'][0]],
                        [self.catalog, dict(self.main, version_id='absent')]):
            with patch.object(Settings, '_telnyx_api_request', side_effect=replies) as check:
                with self.assertRaises(UserError):
                    self.test.action_start_rollout()
                self.assertTrue(all(c.args[0] == 'GET' for c in check.call_args_list))
        self.assertFalse(self.test.deployment)

    def test_unrelated_or_conflicting_criterion_cannot_unlock_traffic(self):
        self._start()
        response = {'data': dict(self.run, status='passed'), 'errors': ['unavailable']}
        with patch.object(Settings, '_telnyx_api_request', return_value=response):
            with self.assertRaises(ValidationError):
                self.test.action_refresh_run()
        for change in ({'destination_version_id': 'wrong'}, {'detail_status': {}}, {'errors': ['failed']},
                       {'detail_status': [{'name': 'Expected outcome', 'status': 'passed', 'error': 'failed'}]},
                       {'detail_status': [{'name': 'Expected outcome', 'status': 'passed', 'errors': ['failed']}]},
                       {'detail_status': [{'name': 'Expected outcome', 'status': 'failed'}]},
                       {'detail_status': [{'name': 'unrelated', 'status': 'passed'}]}):
            with patch.object(Settings, '_telnyx_api_request', return_value=dict(self.run, status='passed', **change)):
                with self.assertRaises(ValidationError):
                    self.test.action_refresh_run()
        self.assertFalse(self.test.rollout_eligible)
        with patch.object(Settings, '_telnyx_api_request') as request:
            with self.assertRaises(UserError):
                self.test.action_start_rollout()
            request.assert_not_called()

    def test_rollout_blocks_messaging_redaction_and_mandatory_transfer_acceptance(self):
        self._pass()
        for extra in ({'enabled_features': ['telephony', 'messaging']},
                      {'telephony_settings': {'recording_settings': {'redaction': ['pii']}}},
                      {'tools': [{'type': 'webhook', 'webhook': {'name': 'request_employee'}}]},
                      {'tools': [{'type': 'transfer', 'transfer': {
                          'warm_transfer_acceptance': {'require_acceptance': True}}}]}):
            with patch.object(Settings, '_telnyx_api_request', side_effect=[
                    self.catalog, dict(self.main, **extra)]) as check:
                with self.assertRaisesRegex(UserError, 'single version'):
                    self.test.action_start_rollout()
                self.assertEqual([x.args[0] for x in check.call_args_list], ['GET', 'GET'])
        self.assistant.with_context(skip_telnyx_ai_sync=True).require_transfer_acceptance = True
        with patch.object(Settings, '_telnyx_api_request') as check:
            with self.assertRaisesRegex(UserError, 'single version'):
                self.test.action_start_rollout()
            check.assert_not_called()

    def test_candidate_with_single_version_requirements_cannot_take_live_traffic(self):
        self.catalog['data'][0]['enabled_features'] = ['telephony', 'messaging']
        self._pass()
        with patch.object(Settings, '_telnyx_api_request', side_effect=[self.catalog, self.main]) as check:
            with self.assertRaisesRegex(UserError, 'single-version'):
                self.test.action_start_rollout()
            self.assertTrue(all(x.args[0] == 'GET' for x in check.call_args_list))

    def test_previous_keypad_version_cannot_take_live_traffic(self):
        self.catalog['data'][0]['tools'] = [{'type': 'webhook', 'webhook': {'name': 'request_employee'}}]
        self._pass()
        with patch.object(Settings, '_telnyx_api_request', side_effect=[self.catalog, self.main]) as check:
            with self.assertRaisesRegex(UserError, 'single-version'):
                self.test.action_start_rollout()
            self.assertEqual([x.args[0] for x in check.call_args_list], ['GET', 'GET'])

    def test_quality_comparison_scopes_one_assistant_and_both_cached_versions(self):
        calls = self.env['connect.call'].sudo()
        data = {'caller': '+12025550129', 'called': '+12025550130', 'direction': 'incoming',
                'status': 'completed', 'telnyx_ai_assistant': self.assistant.id,
                'telnyx_quality_at': fields.Datetime.now(), 'telnyx_ai_version': 'candidate'}
        rows = calls.create([data, dict(data, telnyx_ai_version='main'),
                             dict(data, telnyx_ai_version='unrelated'), dict(data, telnyx_quality_at=False),
                             dict(data, telnyx_ai_assistant=False), dict(data, telnyx_ai_handoff=True)])
        with patch.object(Settings, '_telnyx_api_request') as check:
            action = self.test.action_compare_quality()
            self.assertEqual(action['context'], {'search_default_version': 1})
            self.assertEqual(set(rows.filtered_domain(action['domain']).ids), set(rows[:2].ids))
            main = self.versions.filtered('is_main').action_compare_quality()
            self.assertEqual(rows.filtered_domain(main['domain']), rows[1])
            check.assert_not_called()

    def test_admin_only_and_no_forged_results(self):
        employee = self._create_connect_user('release-user').user
        self._grant_group(employee, 'connect.group_user')
        for record in (self.test, self.version):
            with self.assertRaises(AccessError):
                record.with_user(employee).read(['name'])
        with self.assertRaises(AccessError):
            self.test.with_user(employee).action_run()
        with self.assertRaises(AccessError):
            self.test.with_user(employee).action_compare_quality()
        with self.assertRaises(AccessError):
            self.version.with_user(employee).action_compare_quality()
        with self.assertRaises(AccessError):
            self.test.state = 'passed'
        with self.assertRaises(AccessError):
            self.test.version_stamp = 'other'
        with self.assertRaises(AccessError):
            self.test.with_context(default_history_only=True).copy()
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
            http.return_value.status_code = 200
            http.return_value.json.return_value = None
            with self.assertRaises(ValidationError):
                call('GET', 'ai/assistants/test/canary-deploys', allow_missing=True)
            http.return_value.json.return_value = {}
            http.return_value.status_code = 201
            call('POST', 'ai/assistants/tests', idempotency_key='sample')
            self.assertEqual(http.call_args.kwargs['headers']['Idempotency-Key'], 'sample')
