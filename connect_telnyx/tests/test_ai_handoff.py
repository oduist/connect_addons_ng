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

    def _finished_call(self):
        self._approve()
        self.assistant.write({'specialist_ids': [(4, self.specialist.id)], 'collect_quality': True,
                              'structured_intake': True})
        self.call = self.env['connect.call'].sudo().create({
            'caller': '+12025550183', 'called': '+12025550182', 'direction': 'incoming',
            'status': 'completed', 'routing_company_id': self.env.company.id, 'telnyx_logged': True,
            'telnyx_ai_assistant': self.assistant.id, 'telnyx_ai_conversation_id': 'handoff-test',
        })
        self.channel = self.env['connect.channel'].sudo().create({
            'sid': 'v3:entry', 'call': self.call.id, 'status': 'completed', 'telnyx_capture_verified': True,
        })
        self.remote = {'id': 'handoff-test', 'metadata': {
            'assistant_id': [self.assistant.sid, self.specialist.sid],
            'assistant_version_id': 'approved-v1', 'call_control_id': self.channel.sid,
            'odoo_assistant_id': str(self.assistant.id), 'telnyx_conversation_channel': 'phone_call',
        }}
        self.report = dict(conversation_id='handoff-test', assistant_id=self.specialist.sid,
                           assistant_version_id='approved-v1', user_turn_count=1, assistant_turn_count=2)
        root = {'assistant_id': self.assistant.sid}
        self.turns = [
            dict(role='assistant', text='Green box.', metadata={
                'assistant_id': self.specialist.sid, 'assistant_version_id': 'approved-v1'}),
            dict(role='tool', text='Private result', metadata={'handoff_target_assistant_id': self.specialist.sid}),
            dict(role='assistant', text='Private tool arguments', tool_calls=[{'id': 'a'}],
                 metadata=dict(root, handoff_target_assistant_id=self.specialist.sid)),
            dict(role='user', content=[{'type': 'text', 'text': 'Yes.'}, {'type': 'image', 'text': 'Private'}]),
            dict(role='assistant', text='May I transfer you?', metadata=root),
            dict(role='system', text='Private prompt'),
        ]
        for i, turn in enumerate(reversed(self.turns)):
            turn['sent_at'] = '2026-12-19T13:02:0%dZ' % i
        self.http.side_effect = self._provider
        self.http.reset_mock()

    def _provider(self, method, path, **kwargs):
        self.assertEqual(method, 'GET')
        if path == 'recordings':
            return {'data': []}
        if path == 'ai/conversations/handoff-test':
            return {'data': self.remote}
        if path.endswith('/quality'):
            return {'data': self.report}
        self.assertEqual(path, 'ai/conversations/handoff-test/messages')
        page = kwargs['params']['page[number]']
        return {'data': self.turns[(page - 1) * 3:page * 3],
                'meta': dict(page_number=page, total_pages=2, total_results=6)}

    def _sync(self):
        return self.call._telnyx_sync_ai_conversation(
            self.remote, summary='Confirmed', intake={'topic': 'Private intake'})

    def test_completed_handoff_speech_and_whole_conversation_quality(self):
        self._finished_call()
        recording = self._sync()
        self.assertEqual(recording.call, self.call)
        self.assertEqual(recording.transcript, 'ASSISTANT: May I transfer you?\nUSER: Yes.\nSPECIALIST: Green box.')
        self.assertFalse(recording.telnyx_intake)
        self.assertEqual(self._sync(), recording)
        self.assertTrue(self.call.telnyx_ai_handoff)
        self.assertEqual(self.call.telnyx_ai_assistant, self.assistant)
        self.assertTrue(self.call._telnyx_read_quality(self.remote))
        self.assertIn('AI handoff', self.call.telnyx_quality_assistant)
        self.assertEqual(self.call.telnyx_assistant_turns, 2)
        self.assertEqual(self.call.telnyx_ai_version, self.specialist.version_id)
        self.remote['metadata']['assistant_id'] = self.assistant.sid
        self.assertFalse(self._sync())
        self.assertTrue(self.call.telnyx_ai_handoff)

    def test_reject_unbound_handoff_before_reading_any_speech(self):
        self._finished_call()
        meta = self.remote['metadata']
        for overrides in ({'assistant_id': list(reversed(meta['assistant_id']))}, {'assistant_id': []},
                          {'assistant_id': meta['assistant_id'] + ['third']},
                          {'assistant_id': [self.assistant.sid, 'unapproved']},
                          {'assistant_version_id': 'changed'}, {'call_control_id': 'other'},
                          {'odoo_assistant_id': '0'}, {'telnyx_conversation_channel': 'web_chat'}):
            with self.subTest(overrides=overrides):
                self.remote['metadata'] = dict(meta, **overrides)
                self.assertFalse(self._sync())
        self.remote['metadata'] = meta
        self.channel.telnyx_capture_verified = False
        self.assertFalse(self._sync())
        self.channel.telnyx_capture_verified = True
        self.call.telnyx_ai_conversation_id = False
        self.assertFalse(self._sync())
        self.http.assert_not_called()

    def test_handoff_requires_complete_history_and_a_verified_terminal_speaker(self):
        self._finished_call()
        last = self.turns[0]
        for invalid in [dict(last, sent_at=None), dict(last, metadata={'assistant_id': 'third'}),
                        dict(last, metadata=dict(last['metadata'], assistant_version_id='drift')),
                        dict(last, sent_at='2026-12-19T12:00:00Z')]:
            self.turns[0] = invalid
            self.assertFalse(self._sync())
        self.turns[0] = last
        self.turns.pop()
        self.assertFalse(self._sync())
        self.assertFalse(self.call.telnyx_ai_handoff)
        self.assertFalse(self.env['connect.recording'].search([('call', '=', self.call.id)]))

    def test_handoff_quality_needs_verified_transcript_and_final_version(self):
        self._finished_call()
        with self.assertRaises(UserError):
            self.call.action_telnyx_load_quality()
        self._sync()
        self.report['assistant_version_id'] = 'unapproved'
        self.assertFalse(self.call._telnyx_read_quality(self.remote))
        with self.assertRaises(UserError):
            self.call.action_telnyx_load_quality()
        self.report['assistant_version_id'] = 'approved-v1'
        self.report['assistant_id'] = self.assistant.sid
        with self.assertRaises(UserError):
            self.call.action_telnyx_load_quality()
        self.report['assistant_id'] = self.specialist.sid
        self.call.action_telnyx_load_quality()
        self.assertTrue(self.call.telnyx_quality_at)

    def test_restricted_handoff_skips_all_content(self):
        self._finished_call()
        with patch.object(type(self.call), '_redaction_scope', return_value='pii'):
            result = self._sync()
        self.assertFalse(result.transcript)
        self.assertFalse(result.summary)
        self.http.assert_not_called()

    def test_wait_for_metadata_before_importing_a_new_speaker(self):
        self._finished_call()
        meta = self.remote['metadata']
        self.remote['metadata'] = dict(meta, assistant_id=self.assistant.sid)
        self.assertFalse(self._sync())
        self.assertFalse(self.env['connect.recording'].search([('call', '=', self.call.id)]))
        self.remote['metadata'] = meta
        self.assertTrue(self._sync())

    def test_verified_second_target_cannot_replace_the_original_handoff(self):
        self._finished_call()
        recording = self._sync()
        original = recording.transcript
        another = self.specialist.create({'name': 'Accounts', 'sid': 'accounts'})
        self.http.side_effect = [{'data': dict(self.target, id='accounts', version_id='v2')}, None]
        another.action_verify()
        self.assistant.write({'specialist_ids': [(4, another.id)]})
        self.http.reset_mock()
        self.remote['metadata'].update(assistant_id=[self.assistant.sid, another.sid], assistant_version_id='v2')
        self.assertFalse(self._sync())
        self.assertFalse(self.call._telnyx_read_quality(self.remote))
        self.assertEqual(recording.transcript, original)
        self.http.assert_not_called()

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
