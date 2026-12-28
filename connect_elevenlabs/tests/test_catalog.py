import hashlib
import secrets
import unittest
from unittest.mock import Mock, patch

from psycopg2.extensions import TransactionRollbackError

from odoo.addons.connect.system_parameters import set_system_param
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
        if hasattr(self, 'registry_test_mode'):
            self.enterContext(self.registry_test_mode())
        elif hasattr(self, 'registry_enter_test_mode'):
            self.registry_enter_test_mode()
        else:
            self.registry.enter_test_mode(self.env.cr)
            self.addCleanup(self.registry.leave_test_mode)
        self.settings = self.env['connect.settings'].sudo()._elevenlabs_settings()
        # Exercise the unconfigured paths on upgrades of configured companies too.
        self.settings.write({
            'elevenlabs_enabled': True, 'elevenlabs_api_key': secrets.token_hex(12),
            'elevenlabs_workspace': False, 'elevenlabs_reception_workspace': False,
            'elevenlabs_reseller_enabled': False,
        })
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

    def test_database_conflict_leaves_the_confirmation_unused(self):
        create = 'create_secret_route'
        data = {'body': {'name': 'Test', 'type': 'new', 'value': 'private-input'}}
        ticket = self.review(create, data, {})['ticket']
        with patch.object(type(self.settings), '_elevenlabs_check_conflict', autospec=True,
                          side_effect=TransactionRollbackError()):
            with self.assertRaises(TransactionRollbackError):
                self.run_operation(create, data, {}, ticket)
        self.client.request.assert_not_called()
        self.client.request.return_value = {'secret_id': 'replayed_secret'}
        self.run_operation(create, data, {}, ticket)
        self.assertTrue(self.settings._elevenlabs_owned('secret', 'replayed_secret'))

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

    def test_failed_sensitive_read_can_be_repeated(self):
        params = {'path': {'ticket_id': 'case-1'}}
        for failure in (ProviderError('get_ticket', 503), ValidationError('The response exceeds 32 MiB.')):
            self.client.request.side_effect = failure
            ticket = self.review('get_ticket', params, {})['ticket']
            with unittest.TestCase.assertRaisesRegex(self, ValidationError, str(failure.args[0])[:20]):
                self.run_operation('get_ticket', params, {}, ticket)
        self.client.request.side_effect = None
        self.client.request.return_value = {'id': 'case-1'}
        ticket = self.review('get_ticket', params, {})['ticket']
        self.assertEqual(self.run_operation('get_ticket', params, {}, ticket)['result'], {'id': 'case-1'})

    def test_customer_list_requires_a_linked_agent(self):
        name, consent = 'get_conversation_users_route', {'memory': True}
        with self.assertRaises(ValidationError):
            self.review(name, {}, consent)
        with self.assertRaises(AccessError):
            self.review(name, {'query': {'agent_id': 'unlinked'}}, consent)
        self.env['connect.elevenlabs_agent'].sudo().create({'name': 'Users', 'agent_uid': 'linked-users'})
        self.assertTrue(self.review(name, {'query': {'agent_id': 'linked-users'}}, consent))

    def test_service_prices_check_currency(self):
        self.settings.elevenlabs_reception_workspace = 'business'
        self.client.request.return_value = {'currency': 'other'}
        for rows in ({'variants': [{'duration_minutes': 30, 'price': 20}]},
                     {'add_ons': [{'name': 'Extra', 'add_price': 5}]},
                     {'promotions': [{'name': 'Spring', 'promotional_price': 0}]}):
            params = {'body': dict(rows, name='Repair')}
            ticket = self.review('smb_create_service', params, {})['ticket']
            with self.assertRaises(ValidationError):
                self.run_operation('smb_create_service', params, {}, ticket)
            self.client.request.assert_called_with(
                'smb_get_agent_info', headers={'xi-workspace-id': 'business'})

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
        with self.assertRaises(ValidationError):
            self.review('create_mcp_server_route', {'body': {'config': {
                'url': 'https://:password@tools.example.test', 'name': 'Tools'}}}, {})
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
                ('get_audio_isolation_history', {'has_more': True},
                 {'page': 3, 'search': 'podcast'}, 'page', 4),
                ('get_branches_route', {'meta': {'total': 4, 'page_size': 2, 'page': 1}}, {}, 'page', 2)]:
            result = format_result(response, operations()[operation], query)
            self.assertEqual(result['next'], {'name': key, 'value': value})
        self.assertNotIn('next', format_result({'has_more': False, 'next_doc': 'd'},
                                               operations()['get_workspace_batch_calls'], {}))
        # Without a search the provider ignores the page and repeats the first one.
        self.assertNotIn('next', format_result({'has_more': True},
                                               operations()['get_audio_isolation_history'], {}))
        titles = [item['title'] for item in self.settings.elevenlabs_api_catalog()]
        self.assertEqual(len(titles), len(set(titles)))

    def test_voice_sample_keeps_its_audio_format(self):
        for data, expected in ((b'RIFF\0\0\0\0WAVEfmt ', ('audio/wav', 'wav')), (b'ID3\4', ('audio/mpeg', 'mp3')),
                               (b'\xff\xfb\x90', ('audio/mpeg', 'mp3')), (b'other', ('application/octet-stream', 'bin'))):
            track = format_result(data, operations()['get_audio_from_sample'], {})['download']
            self.assertEqual((track['type'], track['extension']), expected)

    def test_history_download_of_one_item_is_audio(self):
        for data, expected in ((b'PK\3\4', 'zip'), (b'ID3\4', 'mp3'), (b'RIFF\0\0\0\0WAVEfmt ', 'wav')):
            track = format_result(data, operations()['download_speech_history_items'], {})['download']
            self.assertEqual(track['extension'], expected)

    def test_voice_session_accepts_the_provider_signature(self):
        agent = self.env['connect.elevenlabs_agent'].sudo().create({'name': 'Voice', 'agent_uid': 'voice-one'})
        url = 'wss://api.elevenlabs.io/v1/convai/conversation?agent_id=voice-one&conversation_signature=cvtkn_1'
        self.client.request.return_value = {'signed_url': url}
        self.assertEqual(agent.session_voice()['url'], url)
        for invalid in (url.replace('voice-one', 'other'), url + '&conversation_signature=two', url + '&token=two'):
            self.client.request.return_value = {'signed_url': invalid}
            with self.assertRaises(ValidationError):
                agent.session_voice()

    def test_import_all_continues_after_an_invalid_catalog(self):
        model = type(self.settings)
        names = ('elevenlabs_get_models', 'elevenlabs_get_voices', 'elevenlabs_get_dictionaries',
                 'elevenlabs_sync_tools', 'action_sync_from_elevenlabs', 'elevenlabs_sync_ai_agents')
        mocks = {}
        for name in ('elevenlabs_check', *names):
            patcher = patch.object(model, name, autospec=True)
            mocks[name] = patcher.start()
            self.addCleanup(patcher.stop)
        mocks['elevenlabs_get_voices'].side_effect = ValidationError('Invalid or duplicate voice.')
        result = self.settings.elevenlabs_sync()
        self.assertEqual(result['params']['type'], 'warning')
        self.assertIn('duplicate voice', result['params']['message'])
        for name in names:
            mocks[name].assert_called_once()

    def test_registered_endpoint_is_verified_beside_a_duplicate(self):
        set_system_param(self.env, 'connect.api_url', 'https://odoo.example.test')
        self.settings.write({'elevenlabs_post_call_webhook_id': 'current',
                             'elevenlabs_post_call_webhook_secret': 'synthetic'})
        self.settings.invalidate_recordset()
        url = self.settings.elevenlabs_post_call_url
        hooks = [{'webhook_id': uid, 'webhook_url': url, 'auth_type': 'hmac'} for uid in ('old', 'current')]
        self.client.request.return_value = {'webhooks': hooks}
        self.assertEqual(self.settings.elevenlabs_prepare_webhook()['params']['type'], 'success')
        self.client.request.assert_called_once_with('get_workspace_webhooks_route')
        self.client.request.return_value = {'webhooks': [dict(hooks[1], is_disabled=True), hooks[0]]}
        with self.assertRaises(ValidationError):
            self.settings.elevenlabs_prepare_webhook()

    def test_conflict_during_the_listing_stops_the_endpoint_registration(self):
        set_system_param(self.env, 'connect.api_url', 'https://odoo.example.test')
        self.settings.invalidate_recordset()
        self.client.request.return_value = {'webhooks': []}
        with patch.object(type(self.settings), '_elevenlabs_check_conflict', autospec=True,
                          side_effect=TransactionRollbackError()):
            with self.assertRaises(TransactionRollbackError):
                self.settings.elevenlabs_prepare_webhook()
        # The signing secret of an endpoint created before the conflict would be lost.
        self.client.request.assert_called_once_with('get_workspace_webhooks_route')

    def test_reference_voice_data_is_masked_in_review(self):
        params = {'body': {'voice_description': 'A friendly original conversational voice',
                           'reference_audio_base64': 'YXVkaW8='}}
        with self.assertRaises(ValidationError):
            self.review('text_to_voice_design', params, {})
        self.assertNotIn('YXVkaW8=', str(self.review('text_to_voice_design', params, {'voice': True})))

    def test_company_workspace_and_ownership_cannot_be_substituted(self):
        with self.assertRaises(ValidationError):
            self.run_operation('smb_list_products', {}, {})
        self.settings.elevenlabs_reception_workspace = 'front-a'
        with self.assertRaises(ValidationError):
            self.run_operation('smb_list_products', {'headers': {'xi-workspace-id': 'front-b'}}, {})
        partner_company = self.env['res.company'].create({'name': 'Different Reception company'})
        self.assertFalse(self.settings.with_company(partner_company).elevenlabs_reception_workspace)
        params = {'body': {'name': 'Retail item', 'orderable': False}}
        review = self.review('smb_create_product', params, {})
        self.assertEqual(review['preview']['customer_workspace'], 'front-a')
        self.settings.elevenlabs_reception_workspace = 'front-b'
        with self.assertRaises(ValidationError):
            self.run_operation('smb_create_product', params, {}, review['ticket'])
        self.client.request.assert_not_called()
        self.settings.elevenlabs_reception_workspace = 'front-a'
        self.client.request.return_value = {'id': 'prod', 'name': 'Retail item'}
        self.run_operation('smb_create_product', params, {}, review['ticket'])
        self.client.request.assert_called_once_with(
            'smb_create_product', body=params['body'], headers={'xi-workspace-id': 'front-a'}, binary=False)
        path = {'path': {'product_id': 'prod'}}
        self.settings.elevenlabs_reception_workspace = 'front-b'
        with self.assertRaises(AccessError):
            self.review('smb_delete_product', path, {})
        self.settings.elevenlabs_reception_workspace = 'front-a'
        delete = self.review('smb_delete_product', path, {})
        self.client.request.return_value = {}
        self.run_operation('smb_delete_product', path, {}, delete['ticket'])
        with self.assertRaises(AccessError):
            self.review('smb_delete_product', path, {})

    def test_reception_rules_scoped_to_their_receptionist(self):
        self.settings.elevenlabs_reception_workspace = 'front'
        create = {'path': {'agent_id': 'one'}, 'body': {'title': 'Office hours', 'description': 'Check holidays.'}}
        ticket = self.review('smb_add_agent_rule', create, {})['ticket']
        self.client.request.return_value = {'id': 'rule'}
        self.run_operation('smb_add_agent_rule', create, {}, ticket)
        with self.assertRaises(AccessError):
            self.review('smb_delete_agent_rule', {'path': {'agent_id': 'two', 'rule_id': 'rule'}}, {})
        self.assertTrue(self.review('smb_delete_agent_rule', {'path': {'agent_id': 'one', 'rule_id': 'rule'}}, {}))

    def test_reception_prices_stock_and_holidays(self):
        self.settings.elevenlabs_reception_workspace = 'business'
        params = {'body': {'name': 'Retail item', 'price': 12.5}}
        ticket = self.review('smb_create_product', params, {})['ticket']
        self.client.request.return_value = {'currency': 'other'}
        with self.assertRaises(ValidationError):
            self.run_operation('smb_create_product', params, {}, ticket)
        self.client.request.assert_called_once_with('smb_get_agent_info', headers={'xi-workspace-id': 'business'})
        self.client.request.side_effect = [
            {'currency': self.env.company.currency_id.name},
            {'id': 'p', 'name': 'Retail item', 'stock': {'branch': 0}},
        ]
        result = self.run_operation('smb_create_product', params, {}, ticket)
        adjust = next(row for row in result['followups'] if row['operation'] == 'smb_update_product_stock')
        self.assertEqual(adjust['path'], {'product_id': 'p'})
        self.assertEqual(adjust['body'], {'location_id': 'branch', 'expected_on_hand': 0})
        request = {'path': adjust['path'], 'body': dict(adjust['body'], on_hand=7)}
        ticket = self.review('smb_update_product_stock', request, {})['ticket']
        self.client.request.side_effect = ProviderError('smb_update_product_stock', 409)
        with self.assertRaisesRegex(ProviderError, 'Stock changed'):
            self.run_operation('smb_update_product_stock', request, {}, ticket)
        for day in (0, 29):
            holiday = {'start_date': {'day': day, 'month': 2, 'year': 2024},
                       'end_date': {'day': 28, 'month': 2, 'year': 2024}}
            with self.assertRaises(ValidationError):
                self.review('smb_update_holiday', {'path': {'holiday_id': 'h'}, 'body': holiday}, {})

    def test_workspace_admin_and_reseller_opt_in(self):
        admin = new_test_user(self.env, login='el_front_admin', groups='connect.group_admin')
        self.settings.elevenlabs_reception_workspace = 'front'
        ordinary = self.settings.with_user(admin)
        with self.assertRaises(AccessError):
            self.run_operation('smb_list_reseller_workspaces', {}, {})
        self.settings.elevenlabs_reseller_enabled = True
        for op in ('smb_list_reseller_workspaces', 'get_workspace_members', 'smb_list_team_members'):
            with self.subTest(operation=op), self.assertRaises(AccessError):
                ordinary.elevenlabs_api_run(op, {}, {})
        with self.assertRaises(ValidationError):
            self.review('smb_reseller_provision_workspace', {'body': {'business_name': 'Company'}}, {})
        with self.assertRaises(AccessError):
            self.review('invite_users_bulk', {}, {})
        self.client.request.assert_not_called()
        self.client.request.return_value = {'workspaces': [{'workspace_id': 'ws', 'business_name': 'Office'}]}
        page = self.run_operation('smb_list_reseller_workspaces', {}, {})
        self.assertEqual(page['followups'][0]['path'], {'workspace_id': 'ws'})
        self.client.request.assert_called_once_with('smb_list_reseller_workspaces', binary=False)

    def test_ticket_draft_review_and_reply(self):
        partner = self.env['res.partner'].create({'name': 'Buyer', 'email': 'buyer@example.invalid'})
        settings = self.settings
        action = partner.sudo().action_elevenlabs_support()
        self.assertEqual(action['params']['operation'], 'create_ticket')
        body = dict(action['params']['body'], subject='Replacement part')
        contact = {'contact': True}
        with self.assertRaises(ValidationError):
            self.review('create_ticket', {'body': body}, {})
        with self.assertRaises(ValidationError):
            self.review('create_ticket', {'body': dict(body, author={'type': 'requester'})}, contact)
        review = self.review('create_ticket', {'body': body}, contact)
        self.assertEqual(review['preview']['body']['requester']['value'], partner.email)
        self.client.request.assert_not_called()
        self.client.request.return_value = {'id': 'case-1', 'subject': 'Replacement part'}
        result = self.run_operation('create_ticket', {'body': body}, contact, review['ticket'])
        reply = result['followups'][0]
        self.assertEqual(reply['path'], {'ticket_id': 'case-1'})
        self.assertEqual(reply['body']['visibility'], 'internal')
        data = {'path': reply['path'], 'body': dict(reply['body'], author={'type': 'human_agent'}, body='Checking')}
        note = self.review(reply['operation'], data, contact)
        data['body']['visibility'] = 'public'
        with self.assertRaises(ValidationError):
            settings.elevenlabs_api_run(reply['operation'], data, contact, note['ticket'])
        self.client.request.assert_called_once()
        user = new_test_user(self.env, login='el_support_reader', groups='connect.group_user')
        with self.assertRaises(AccessError):
            partner.with_user(user).action_elevenlabs_support()

    def test_support_recipient_must_match_one_directory(self):
        body = {'author': {'type': 'human_agent'}, 'subject': 'Replacement part'}
        for requester in (None, {'type': 'email', 'value': 'a@example.invalid', 'full_name': 'Buyer'},
                          {'type': 'user_id', 'value': 'usr_12'},
                          {'type': 'slack', 'team_id': 'T12', 'user_id': 'U4'}):
            with self.subTest(requester=requester):
                result = self.review('create_ticket', {'body': dict(body, requester=requester)}, {'contact': True})
                self.assertEqual(result['preview']['body']['requester'], requester)
        for requester in ({}, {'type': []}, {'type': 'user_id', 'value': ' '},
                          {'type': 'email', 'value': 'a@example.invalid, b@example.invalid'},
                          {'type': 'email', 'value': 'bad address'}, {'type': 'email', 'value': {}},
                          {'type': 'slack', 'team_id': 'T12'},
                          {'type': 'user_id', 'value': 'U4', 'team_id': 'T12'}):
            with self.subTest(requester=requester), self.assertRaises(ValidationError):
                self.review('create_ticket', {'body': dict(body, requester=requester)}, {'contact': True})
        with self.assertRaises(ValidationError):
            self.review('create_ticket_message', {
                'path': {'ticket_id': 'case-4'},
                'body': {'author': body['author'], 'body': '  ', 'visibility': 'public'},
            }, {'contact': True})
        self.client.request.assert_not_called()

    def test_support_list_and_sensitive_reads(self):
        self.client.request.return_value = {
            'results': [{'id': 't', 'subject': 'Repair', 'status': 'open', 'priority': 'high'}],
            'next_cursor': 'c2', 'has_more': True,
        }
        page = self.run_operation('list_tickets', {}, {})
        self.assertEqual(page['next'], {'name': 'cursor', 'value': 'c2'})
        action = page['followups'][0]
        self.assertEqual(action['operation'], 'get_ticket')
        self.assertEqual(action['path'], {'ticket_id': 't'})
        with self.assertRaises(ValidationError):
            self.run_operation('get_ticket', {'path': action['path']}, {})
        self.client.request.assert_called_once()

    def test_music_preview_has_no_agent_side_effect(self):
        agent = self.env['connect.elevenlabs_agent'].sudo().create({'name': 'Queue', 'agent_uid': 'queue-one'})
        action = agent.action_elevenlabs_hold()
        self.assertEqual(action['params']['agent'], 'queue-one')
        self.assertEqual(action['params']['operation'], 'generate')
        data = {'query': {'output_format': 'mp3_48000_128'}, 'body': {
            'prompt': 'Calm piano', 'force_instrumental': True, 'model_id': 'music_v2', 'music_length_ms': 30000}}
        with self.assertRaises(ValidationError):
            self.review('generate', data, {})
        consent = {'impact': True}
        ticket = self.review('generate', data, consent)['ticket']
        self.client.request.assert_not_called()
        self.client.request.return_value = b'ID3'
        music = self.run_operation('generate', data, consent, ticket)
        self.assertEqual(music['download'], {'type': 'audio/mpeg', 'extension': 'mp3', 'data': 'SUQz'})
        self.client.request.assert_called_once_with('generate', **data, binary=True)
        upload = {'path': {'agent_id': 'queue-one'}, 'body': {
            'hold_audio_file': {'filename': 'queue.mp3', 'data': music['download']['data']}}}
        with self.assertRaises(ValidationError):
            self.run_operation('post_agent_hold_audio_route', upload, {}, ticket)
        self.client.request.assert_called_once()
        reviewed = self.review('post_agent_hold_audio_route', upload, {})
        self.assertNotIn('SUQz', str(reviewed))
        self.assertIn('queue.mp3', str(reviewed))

    def test_training_nested_receipts_and_rights(self):
        data = {'body': {'name': 'Installation guide'}}
        with self.assertRaises(ValidationError):
            self.review('add_project', data, {})
        rights = {'media_rights': True}
        ticket = self.review('add_project', data, rights)['ticket']
        self.client.request.return_value = {'project': {'project_id': 'guide'}}
        self.run_operation('add_project', data, rights, ticket)
        self.assertTrue(self.review('delete_project', {'path': {'project_id': 'guide'}}, {}))
        with self.assertRaises(AccessError):
            self.review('delete_project', {'path': {'project_id': 'other'}}, {})
        # The first connection test links the workspace. Earlier receipts stay valid.
        self.settings.write({
            'elevenlabs_workspace': 'linked',
            'elevenlabs_checked_key': hashlib.sha256(self.settings.elevenlabs_api_key.encode()).hexdigest()})
        params = {'path': {'project_id': 'guide'}}
        ticket = self.review('delete_project', params, {})['ticket']
        self.client.request.return_value = {}
        self.run_operation('delete_project', params, {}, ticket)
        with self.assertRaises(AccessError):
            self.review('delete_project', params, {})
        with self.assertRaises(ValidationError):
            self.review('dubbing_project_create', {'body': {}}, rights)
        with self.assertRaises(ValidationError):
            self.review('dubbing_project_create', {'body': {'source_url': 'https://u:p@example.org/clip'}}, rights)
        self.assertEqual(format_result(b'zip', {'response': 'application/x-zip'}, {})['download']['extension'], 'zip')
