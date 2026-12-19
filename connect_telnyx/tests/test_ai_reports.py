import json
from unittest.mock import patch

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from ..models.ai_results import INTAKE_SCHEMA, parse_intake, quality_values, split_insights
from ..models.settings import Settings
from .test_ai_assistant import TelnyxAssistantCommon


@tagged('post_install', '-at_install')
class TestTelnyxAIReports(TelnyxAssistantCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('telnyx_intake_insight_id', 'facts')
        cls.settings.set_param('telnyx_intake_group_id', 'facts-group')
        cls.assistant.write({'structured_intake': True, 'collect_quality': True})
        cls.owner = cls._create_connect_user('quality_owner').user
        cls.peer = cls._create_connect_user('quality_peer').user
        cls.call = cls.env['connect.call'].create({
            'caller': '+12025550183', 'called': '+12025550182', 'direction': 'incoming',
            'status': 'completed', 'routing_company_id': cls.env.company.id, 'answered_user': cls.owner.id,
            'telnyx_ai_assistant': cls.assistant.id, 'telnyx_ai_conversation_id': 'qa-conv',
        })
        cls.env['connect.channel'].create({'sid': 'qa-control', 'call': cls.call.id, 'status': 'completed'})
        cls.conversation = {'id': 'qa-conv', 'metadata': {
            'call_control_id': 'qa-control', 'assistant_id': cls.assistant.sid}}
        cls.facts = {'topic': 'Bicycle quote', 'quantity': 2, 'product': 'Electric cargo bike',
                     'requested_date': '2027-01-19', 'outcome': 'Request recorded', 'next_step': 'Send a quote'}
        cls.quality = dict(conversation_id='qa-conv', assistant_id=cls.assistant.sid,
                           assistant_version_id='20261120T1331', task_success=False,
                           response_latency_p50_ms=740, response_latency_p95_ms=1120,
                           loop_detected=False, error_count=1, stt_failure=True)
        cls.items = [{'insight_id': 'facts', 'result': cls.facts},
                     {'insight_id': 'insight-test', 'result': 'A bakery needs bikes.'}]

    def test_strict_separation_of_summary_and_facts(self):
        for raw in (self.facts, json.dumps(self.facts)):
            items = [dict(self.items[0], result=raw), self.items[1]]
            self.assertEqual(split_insights(items, 'insight-test', 'facts'), ('A bakery needs bikes.', self.facts))
        for items in [[{'result': json.dumps(self.facts)}], [{'result': self.facts}],
                      [{'result': 'Unrelated', 'insight_id': 'other'}]]:
            self.assertEqual(split_insights(items, 'insight-test', 'facts'), ('', {}))
        for raw in [dict(self.facts, quantity=True), dict(self.facts, requested_date='tomorrow'),
                    dict(self.facts, extra=True), '{"topic":"x","topic":"y"}', {}, ['invalid']]:
            self.assertFalse(parse_intake(raw))

    def test_separate_group_reuses_existing_summary(self):
        self.assertEqual(self.assistant._remote_payload()['insight_settings']['insight_group_id'], 'facts-group')
        self.settings.set_param('telnyx_intake_group_id', False)
        self.settings.set_param('telnyx_intake_insight_id', False)
        responses = [{'data': {'id': 'typed'}}, {'data': {'id': 'two'}}, {}, {}]
        with patch.object(Settings, '_telnyx_api_request', autospec=True, side_effect=responses) as api:
            self.assertEqual(self.assistant._ensure_intake_group(), 'two')
            self.assertEqual(self.assistant._ensure_intake_group(), 'two')
        self.assertEqual(api.call_count, 4)
        self.assertEqual(api.call_args_list[0].kwargs['payload']['json_schema'], INTAKE_SCHEMA)
        self.assertIn('two/insights/insight-test/assign', api.call_args_list[2].args[2])
        self.assistant.structured_intake = False
        self.assertEqual(self.assistant._remote_payload()['insight_settings']['insight_group_id'], 'group-test')

    def test_webhook_and_poll_keep_private_intake_on_one_recording(self):
        self.settings.set_param('telnyx_private_analysis', True)

        def response(_settings, _method, path, **kwargs):
            if path == 'ai/conversations/qa-conv':
                return {'data': self.conversation}
            if path.endswith('/messages'):
                return {'data': [{'role': 'user', 'text': 'A quote please.'}]}
            if path.endswith('/conversations-insights'):
                return {'data': [{'conversation_insights': self.items}]}
            if path == 'recordings':
                return {'data': []}
            raise AssertionError(path)

        event = {'data': {'payload': {'call_control_id': 'qa-control', 'results': self.items}}}
        with patch.object(Settings, '_telnyx_api_request', autospec=True, side_effect=response):
            recording = self.call._telnyx_apply_ai_insights(event)
            self.assertEqual(self.call._telnyx_sync_ai_conversation(self.conversation), recording)
            self.assertFalse(self.call._telnyx_apply_ai_insights({
                'conversation_id': 'qa-conv', 'call_control_id': 'unrelated', 'results': self.items}))
        self.assertTrue(recording.telnyx_analysis_restricted)
        self.assertEqual(recording.telnyx_intake, self.facts)
        self.assertEqual(recording.telnyx_quantity, 2)
        self.assertEqual(str(recording.telnyx_requested_date), '2027-01-19')
        self.assertIn('A bakery needs bikes.', recording.summary)
        self.assertNotIn('cargo bike', recording.summary)
        self.assertFalse(self.call.summary)
        with self.assertRaises(AccessError):
            recording.telnyx_intake = {}

    def test_quality_exact_call_version_and_reader_scope(self):
        with patch.object(Settings, '_telnyx_api_request', autospec=True, return_value={'data': self.quality}) as api:
            self.assertTrue(self.call._telnyx_read_quality())
            self.assertFalse(self.call._telnyx_read_quality())
        self.assertEqual(api.call_count, 1)
        self.assertEqual(api.call_args.args[2], 'ai/conversations/qa-conv/quality')
        self.assertEqual(self.call.telnyx_ai_task, 'failure')
        self.assertEqual(self.call.telnyx_ai_version, self.quality['assistant_version_id'])
        self.assertEqual(self.call.telnyx_latency_p50, 740)
        self.assertNotIn('telnyx_first_speech_ms', self.call.telnyx_quality_present)
        self.assertEqual(self.call.telnyx_ai_failures, 'STT')
        self.assertEqual(self.call.with_user(self.owner).telnyx_ai_loop, 'no')
        self.assertFalse(self.call.with_user(self.peer).has_access('read'))
        with self.assertRaises(AccessError):
            self.call.with_user(self.owner).telnyx_ai_task = 'success'

    def test_quality_unavailable_and_invalid_records(self):
        for changes in [{'assistant_id': 'other'}, {'conversation_id': 'other'}, {'error_count': -1},
                        {'loop_detected': 'true'}, {'response_latency_p95_ms': True}]:
            self.assertFalse(quality_values(dict(self.quality, **changes), 'qa-conv', self.assistant.sid))
        unknown = quality_values(dict(self.quality, task_success=None), 'qa-conv', self.assistant.sid)
        self.assertEqual(unknown['telnyx_ai_task'], 'unknown')
        with patch.object(Settings, '_telnyx_api_request', side_effect=ValidationError('Pending')) as api:
            self.assistant.collect_quality = False
            self.assertFalse(self.call._telnyx_read_quality())
            self.assistant.collect_quality = True
            self.assertFalse(self.call._telnyx_read_quality())
            self.assertFalse(self.call._telnyx_read_quality())
        self.assertEqual(api.call_count, 1)
        self.assertFalse(self.call.telnyx_quality_at)
