from odoo.addons.connect import compat
import json
from unittest.mock import patch

from lxml import etree

from odoo.exceptions import AccessError, UserError, ValidationError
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

    def test_failed_assignment_does_not_cache_an_incomplete_intake_group(self):
        self.settings.set_param('telnyx_intake_group_id', False)
        responses = [{'data': {'id': 'new-group'}}, {}, {'errors': ['not assigned']}]
        with patch.object(Settings, '_telnyx_api_request', side_effect=responses):
            with self.assertRaises(ValidationError):
                self.assistant._ensure_intake_group()
        self.assertFalse(self.settings.get_param('telnyx_intake_group_id'))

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

    def test_report_opens_with_quality_first_without_changing_normal_calls(self):
        action = self.env.ref('connect_telnyx.action_telnyx_quality')
        detail = self.env.ref('connect_telnyx.view_telnyx_quality_detail')
        self.assertEqual(action.views, [(self.env.ref('connect_telnyx.view_telnyx_quality_list').id, 'tree'),
                                        (detail.id, 'form')])
        calls = self.call.with_user(self.owner)
        # The regular Calls action does not specify a view ID. Exercise the
        # same default selection as the actual menu, including search.
        ledger = etree.fromstring(calls.fields_view_get(view_type='tree')['arch'])
        self.assertTrue(ledger.xpath("//field[@name='caller']"))
        self.assertTrue(ledger.xpath("//field[@name='called']"))
        self.assertTrue(ledger.xpath("//field[@name='duration_human']"))
        self.assertFalse(ledger.xpath("//field[@name='telnyx_quality_present']"))
        filters = etree.fromstring(calls.fields_view_get(view_type='search')['arch'])
        self.assertTrue(filters.xpath("//field[@name='caller']"))
        self.assertEqual(action.search_view_id, self.env.ref('connect_telnyx.view_telnyx_quality_search'))
        report = etree.fromstring(calls.fields_view_get(detail.id, 'form')['arch'])
        regular = etree.fromstring(calls.fields_view_get(view_type='form')['arch'])
        self.assertTrue(report.xpath("//sheet/group[1][@name='telnyx_quality_report']"))
        self.assertEqual(len(report.xpath("//field[@name='telnyx_ai_task']")), 1)
        self.assertTrue(report.xpath("//sheet/group[1]//button[@name='action_telnyx_quality_callback']"))
        self.assertTrue(regular.xpath("//page[@name='telnyx']//field[@name='telnyx_ai_task']"))
        self.assertFalse(regular.xpath("//sheet/group[1][@name='telnyx_quality_report']"))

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
        self.assertFalse(compat.has_access(self.call.with_user(self.peer), 'read'))
        with self.assertRaises(AccessError):
            self.call.with_user(self.owner).telnyx_ai_task = 'success'

    def test_historical_report_for_a_removed_assistant_is_metadata_only(self):
        admin = self.env.ref('base.user_admin')
        self.call.write({'telnyx_logged': True, 'telnyx_ai_assistant': False})
        conversation = dict(self.conversation, metadata=dict(
            self.conversation['metadata'], assistant_version_id=self.quality['assistant_version_id']))
        with patch.object(Settings, '_telnyx_api_request', side_effect=[
                {'data': conversation}, dict(self.quality, end_reason='timeout')]) as api:
            with self.assertRaises(AccessError):
                self.call.with_user(self.owner).action_telnyx_load_quality()
            api.assert_not_called()
            self.call.with_user(admin).action_telnyx_load_quality()
            self.call.with_user(admin).action_telnyx_load_quality()
        self.assertEqual([a.args for a in api.call_args_list], [
            ('GET', 'ai/conversations/qa-conv'), ('GET', 'ai/conversations/qa-conv/quality')])
        self.assertTrue(self.call.telnyx_quality_at)
        self.assertFalse(self.call.telnyx_ai_assistant or self.call.transcript)
        self.assertEqual(self.call.with_user(self.owner).telnyx_latency_p95, 1120)
        self.assertEqual(self.call.with_user(self.owner).telnyx_quality_assistant, 'Unlinked')
        self.assertEqual(self.call.with_user(self.owner).telnyx_quality_ending, 'Timeout')
        self.assertEqual(self.call.telnyx_ai_end_reason, 'timeout')
        self.assertFalse(compat.has_access(self.call.with_user(self.peer), 'read'))

    def test_background_report_waits_for_matching_conversation_version(self):
        remote = dict(self.conversation, metadata=dict(self.conversation['metadata'], assistant_version_id='v1'))
        with patch.object(Settings, '_telnyx_api_request', return_value={'data': self.quality}):
            self.assertFalse(self.call._telnyx_read_quality(remote))
        self.assertFalse(self.call.telnyx_quality_at)
        self.assertFalse(self.call.telnyx_ai_version)
        # Allow the next scheduled attempt to run.
        self.call.sudo().telnyx_quality_attempt = False
        with patch.object(Settings, '_telnyx_api_request', return_value={'data': dict(
                self.quality, assistant_version_id='v1')}):
            self.assertTrue(self.call._telnyx_read_quality(remote))
        self.assertTrue(self.call.telnyx_quality_at)
        self.assertEqual(self.call.telnyx_ai_version, 'v1')

    def test_historical_report_needs_unique_finished_call_and_matching_version(self):
        self.call.telnyx_logged = True
        meta = dict(self.conversation['metadata'], assistant_version_id=self.quality['assistant_version_id'])
        for mismatch in ({'call_control_id': 'not-this-call'}, {'assistant_id': 'not-this-assistant'},
                         {'assistant_version_id': 'different'}, {'assistant_id': None}):
            with patch.object(Settings, '_telnyx_api_request', side_effect=[
                    dict(self.conversation, metadata=dict(meta, **mismatch)), self.quality]):
                with self.assertRaises(UserError):
                    self.call.action_telnyx_load_quality()
            self.assertFalse(self.call.telnyx_quality_at)
        self.call.channels.status = 'in-progress'
        with patch.object(Settings, '_telnyx_api_request', return_value=dict(self.conversation, metadata=meta)) as api:
            with self.assertRaises(UserError):
                self.call.action_telnyx_load_quality()
            api.assert_called_once()
        self.call.channels.status = 'completed'
        self.assistant.collect_quality = False
        with patch.object(Settings, '_telnyx_api_request') as api:
            with self.assertRaises(UserError):
                self.call.action_telnyx_load_quality()
            api.assert_not_called()
        self.assertFalse(self.call.telnyx_quality_at)

    def test_report_does_not_accept_defaults_or_disclose_carrier_details(self):
        admin = self.env.ref('base.user_admin')
        with self.assertRaises(AccessError):
            self.call.with_user(admin).with_context(default_telnyx_ai_errors=17).create({
                'caller': '+12025550183', 'called': '+12025550182', 'direction': 'incoming'})
        self.call.telnyx_logged = True
        with patch.object(Settings, '_telnyx_api_request', side_effect=UserError('private provider details')):
            with self.assertRaises(UserError) as error:
                self.call.with_user(admin).action_telnyx_load_quality()
            self.assertNotIn('private provider details', str(error.exception))
        self.assertFalse(self.call.telnyx_quality_at)

    def test_quality_error_envelope_never_publishes_metrics(self):
        self.call.telnyx_logged = True
        meta = dict(self.conversation['metadata'], assistant_version_id=self.quality['assistant_version_id'])
        for nested in (False, True):
            for key in ('error', 'errors'):
                self.call.sudo().telnyx_quality_attempt = False
                response = {'data': dict(self.quality)}
                (response['data'] if nested else response)[key] = ['unavailable']
                with patch.object(Settings, '_telnyx_api_request', side_effect=[
                        dict(self.conversation, metadata=meta), response, response]) as request:
                    with self.assertRaises(UserError):
                        self.call.action_telnyx_load_quality()
                    self.assertFalse(self.call._telnyx_read_quality())
                    self.assertEqual(request.call_count, 3)
                self.assertFalse(self.call.telnyx_quality_at)
        with patch.object(Settings, '_telnyx_api_request', side_effect=[
                dict(self.conversation, metadata=meta), {'data': self.quality}]):
            self.call.action_telnyx_load_quality()
        self.assertTrue(self.call.telnyx_quality_at)

    def test_live_call_and_version_only_result_do_not_finalize_quality(self):
        partial = {k: self.quality[k] for k in ('conversation_id', 'assistant_id', 'assistant_version_id')}
        with patch.object(Settings, '_telnyx_api_request', return_value=partial) as api:
            self.call.status = 'in-progress'
            self.assertFalse(self.call._telnyx_read_quality())
            api.assert_not_called()
            self.call.status = 'completed'
            self.assertFalse(self.call._telnyx_read_quality())
            api.assert_called_once()
        self.assertFalse(self.call.telnyx_quality_at)
        self.assertTrue(self.call.telnyx_quality_attempt)
        result = quality_values(dict(partial, task_success=False), 'qa-conv', self.assistant.sid)
        self.assertEqual(result['telnyx_ai_task'], 'failure')

    def test_failed_transfer_does_not_hide_the_quality_report(self):
        calls = self.env['connect.call']
        root = {'CallSid': 'qa-failed-dial', 'From': '+12025550183', 'To': '+12025550182'}
        call = calls.browse(calls._on_telnyx_call_status(
            dict(root, CallStatus='in-progress', Direction='inbound')))
        call.write({'telnyx_ai_assistant': self.assistant.id, 'telnyx_ai_conversation_id': 'qa-failed'})
        calls._on_telnyx_call_status({'CallSid': 'qa-failed-child', 'ParentCallSid': root['CallSid'],
                                      'CallStatus': 'no-answer', 'From': root['From'], 'To': 'sip:agent@example.test'})
        report = dict(self.quality, conversation_id='qa-failed')
        with patch.object(Settings, '_telnyx_api_request', return_value={'data': report}) as api:
            self.assertFalse(call._telnyx_read_quality())
            api.assert_not_called()
            calls._on_telnyx_call_status(dict(root, CallStatus='completed', CallDuration='90'))
            self.assertEqual(call.status, 'no-answer')
            self.assertTrue(call._telnyx_read_quality())
        self.assertTrue(call.telnyx_quality_at)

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
