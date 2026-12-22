import secrets
import unittest
from unittest.mock import Mock, patch

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged

from ..api.client import ProviderError, operations
from ..api.policy import CHANGE, CREATES, MANAGED, NATIVE, READ, SERVER, policy
from ..models.api_catalog import format_result


@tagged('post_install', '-at_install')
class TestCatalog(TransactionCase):
    def setUp(self):
        super().setUp()
        # Receipt writers use an independent cursor. Keep their changes
        # inside the case's savepoint, including when a request fails.
        self.env.flush_all()
        if hasattr(self, 'registry_enter_test_mode'):
            self.registry_enter_test_mode()
        else:
            self.registry.enter_test_mode(self.env.cr)
            self.addCleanup(self.registry.leave_test_mode)
        self.settings = self.env['connect.settings'].sudo()._elevenlabs_settings()
        self.settings.write({'elevenlabs_enabled': True, 'elevenlabs_api_key': secrets.token_hex(12),
                             'elevenlabs_workspace': False})
        self.client = Mock()
        factory = patch.object(type(self.settings), '_elevenlabs_api', return_value=self.client)
        factory.start()
        self.addCleanup(factory.stop)
        self.review = self.settings.elevenlabs_api_review
        self.run_operation = self.settings.elevenlabs_api_run

    def test_exact_policy_and_form_routes(self):
        seen = set()
        for category in (NATIVE, SERVER, READ, CHANGE, CREATES, MANAGED):
            self.assertFalse(seen.intersection(category))
            seen.update(category)
        self.assertEqual(seen, set(operations()))
        self.assertEqual(len(seen), len(self.settings.elevenlabs_api_catalog()))
        self.assertIsNone(policy('unreviewed'))
        for name, row in operations().items():
            options = policy(name)
            with self.subTest(operation=name):
                if options['mode'] == 'form':
                    self.assertTrue(self.env.ref(options['action']))
                if options['mode'] != 'catalog':
                    with self.assertRaises(AccessError):
                        self.run_operation(name, {}, {})
                    continue
                if row['method'] != 'GET':
                    self.assertTrue(options['review'])
                if row['method'] == 'DELETE':
                    self.assertIn(name, MANAGED)
                    self.assertIn(MANAGED[name][1], row['path_params'])
        self.client.request.assert_not_called()

    def test_admin_guard_and_no_arbitrary_rpc(self):
        user = new_test_user(self.env, login='el_catalog_read', groups='connect.group_user')
        reader = self.env['connect.settings'].with_user(user)
        with self.assertRaises(AccessError):
            reader.elevenlabs_api_catalog()
        with self.assertRaises(AccessError):
            reader.elevenlabs_api_run('get_models', {}, {})
        for params in ({'url': 'https://other.invalid'}, {'headers': {}}, {'method': 'DELETE'}):
            with self.assertRaises(ValidationError):
                self.run_operation('get_models', params, {})
        with self.assertRaises(ValidationError):
            self.review('speech_to_text', {'query': {'token': 'ignored'}, 'body': {'model_id': 'scribe_v2'}}, {})
        with self.assertRaises(ValidationError):
            self.run_operation('get_models', {}, {'extra': True})
        stt = next(v for v in self.settings.elevenlabs_api_catalog() if v['name'] == 'speech_to_text')
        self.assertNotIn('token', stt['query_params'])
        with self.assertRaises(ValidationError):
            self.run_operation('unknown', {}, {})
        self.client.request.assert_not_called()

    def test_review_bound_to_body_first_party_receipt_and_usage(self):
        create = 'create_secret_route'
        data = {'body': {'name': 'Test', 'type': 'new', 'value': 'private-input'}}
        review = self.review(create, data, {})
        self.assertNotIn('private-input', str(review))
        with self.assertRaises(ValidationError):
            self.run_operation(create, data, {})
        with self.assertRaises(ValidationError):
            self.run_operation(create, {'body': dict(data['body'], name='Changed')}, {}, review['ticket'])
        self.client.request.assert_not_called()
        self.client.request.return_value = {'secret_id': 'new_secret', 'value': 'private-reply'}
        result = self.run_operation(create, data, {}, review['ticket'])
        self.assertNotIn('private-reply', str(result))
        self.assertTrue(self.settings._elevenlabs_owned('secret', 'new_secret'))
        with self.assertRaises(ValidationError):
            self.run_operation(create, data, {}, review['ticket'])
        self.client.request.assert_called_once()
        with self.assertRaises(AccessError):
            self.review('delete_secret_route', {'path': {'secret_id': 'somebody_else'}}, {})
        params = {'path': {'secret_id': 'new_secret'}}
        ticket = self.review('delete_secret_route', params, {})['ticket']
        self.client.request.return_value = {}
        self.run_operation('delete_secret_route', params, {}, ticket)
        self.assertFalse(self.settings._elevenlabs_owned('secret', 'new_secret'))

    def test_uncertain_write_holds_across_tickets(self):
        name = 'text_to_speech_full'
        params = {'path': {'voice_id': 'sample'}, 'body': {'text': 'Test text'}}
        self.client.request.side_effect = ProviderError(name)
        ticket = self.review(name, params, {})['ticket']
        # Odoo's assertRaises rolls back all nested cursor savepoints.
        # Keep the simulated independent receipt after the expected error.
        with unittest.TestCase.assertRaises(self, ProviderError):
            self.run_operation(name, params, {}, ticket)
        new_ticket = self.review(name, params, {})['ticket']
        with self.assertRaises(ValidationError):
            self.run_operation(name, params, {}, new_ticket)
        with self.assertRaises(ValidationError):
            self.run_operation(name, dict(params, query={'enable_logging': None}), {}, new_ticket)
        self.client.request.assert_called_once()
        rec = self.env['connect.elevenlabs_event'].search([
            ('operation', '=', name), ('state', '=', 'unknown')], limit=1)
        self.assertTrue(rec)
        self.assertFalse(rec.payload)
        rec.action_reconciled()
        self.env.flush_all()
        self.client.request.side_effect = None
        self.client.request.return_value = b'ID3'
        self.assertIn('download', self.run_operation(name, params, {}, new_ticket))

    def test_voice_memory_mcp_and_branch_controls(self):
        upload = {'body': {'name': 'Sample', 'files': [{'filename': 'voice.wav', 'data': 'YXVkaW8='}]}}
        for name, params in [
            ('add_voice', upload), ('export_user_memory_route', {'path': {'agent_id': 'remote'},
                                                                 'body': {'user_id': 'customer'}}),
        ]:
            with self.assertRaises(ValidationError):
                self.review(name, params, {})
        review = self.review('add_voice', upload, {'voice': True})
        self.assertNotIn('YXVkaW8=', str(review))
        self.client.request.return_value = {'can_use_mcp_servers': False}
        with self.assertRaises(ValidationError):
            self.run_operation('list_mcp_servers_route', {}, {})
        self.client.request.assert_called_once_with('get_settings_route')
        with self.assertRaises(AccessError):
            self.review('update_branch_route', {'path': {'agent_id': 'a', 'branch_id': 'b'},
                                                'body': {'is_archived': True}}, {})
        with self.assertRaises(ValidationError):
            self.review('create_mcp_server_route', {'body': {'config': {
                'url': 'https://tools.example.test', 'approval_policy': 'auto_approve_all'}}}, {})

    def test_response_pagination_and_audio(self):
        self.client.request.return_value = {'voices': [], 'next_page_token': 'p2', 'has_more': True,
                                            'headers': {'Authorization': 'private'}}
        result = self.run_operation('get_user_voices_v2', {}, {})
        self.assertNotIn('private', str(result))
        self.assertEqual(result['next'], {'name': 'next_page_token', 'value': 'p2'})
        audio = format_result([{'audio_base64': 'YQ=='}, {'audio_base64': 'Yg=='}],
                              operations()['text_to_speech_stream_with_timestamps'], {})
        self.assertEqual(audio['download']['data'], 'YWI=')
        self.assertEqual(audio['result'], [{}, {}])
        samples = format_result({'previews': [{'generated_voice_id': 'a', 'audio_base_64': 'Yg=='}]},
                                operations()['text_to_voice_design'], {})
        self.assertEqual(samples['previews'][0]['track']['data'], 'Yg==')
        self.assertEqual(samples['result']['previews'], [{'generated_voice_id': 'a'}])

    def test_scoped_settings_and_new_llm_prices_survive_display(self):
        # Live responses can contain permitted scalar fields where the
        # published schema currently describes only a withheld marker.
        settings = {'ban': None, 'analysis_llm_billed': False, 'other': {'withheld': True}}
        scoped = {'platform_settings': settings, 'request_headers': {'Authorization': 'private'}}
        shown = format_result(scoped, operations()['get_agent_scoped_route'], {})['result']
        self.assertEqual(shown['platform_settings'], settings)
        self.assertNotIn('private', str(shown))
        prices = {'llm_prices': [{'llm': 'future-model', 'price_per_minute': 0.25}]}
        for operation in ('get_public_llm_expected_cost_calculation',
                          'get_agent_llm_expected_cost_calculation',
                          'get_agent_llm_expected_cost_calculation_scoped'):
            with self.subTest(operation=operation):
                self.assertEqual(format_result(prices, operations()[operation], {})['result'], prices)

    def test_pagination_flavors_and_identity(self):
        for operation, response, query, key, value in [
                ('get_workspace_batch_calls', {'has_more': True, 'next_doc': 'd'}, {}, 'last_doc', 'd'),
                ('get_speech_history', {'has_more': True, 'last_history_item_id': 'h'}, {},
                 'start_after_history_item_id', 'h'),
                ('get_library_voices', {'has_more': True}, {}, 'page', 1),
                ('get_audio_isolation_history', {'has_more': True}, {'page': 3}, 'page', 4),
                ('get_branches_route', {'meta': {'total': 4, 'page_size': 2, 'page': 1}}, {}, 'page', 2)]:
            result = format_result(response, operations()[operation], query)
            self.assertEqual(result['next'], {'name': key, 'value': value})
        self.assertNotIn('next', format_result({'has_more': False, 'next_doc': 'd'},
                                               operations()['get_workspace_batch_calls'], {}))
        titles = [item['title'] for item in self.settings.elevenlabs_api_catalog()]
        self.assertEqual(len(titles), len(set(titles)))

    def test_reference_voice_data_is_masked_in_review(self):
        params = {'body': {'voice_description': 'A friendly original conversational voice',
                           'reference_audio_base64': 'YXVkaW8='}}
        with self.assertRaises(ValidationError):
            self.review('text_to_voice_design', params, {})
        self.assertNotIn('YXVkaW8=', str(self.review('text_to_voice_design', params, {'voice': True})))
