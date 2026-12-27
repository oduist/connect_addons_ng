# -*- coding: utf-8 -*-
from odoo.addons.connect import compat
import base64
from unittest.mock import MagicMock, patch

from odoo import SUPERUSER_ID, api
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from odoo.addons.connect.models.settings import Settings as CoreSettings
from odoo.addons.connect_telnyx.models.settings import Settings

from ..models.outgoing_callerid import _INVENTORY
from .common import TelnyxTestCommon


class TelnyxAssistantCommon(TelnyxTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.config_parameter'].sudo().set_param(
            'connect.api_url', 'https://odoo.example.test/')
        cls.env['connect.settings'].sudo().set_param(
            'telnyx_api_key', 'test-api-key')
        cls.env['connect.settings'].sudo().set_param(
            'telnyx_ai_summary_insight_id', 'insight-test')
        cls.env['connect.settings'].sudo().set_param(
            'telnyx_ai_summary_group_id', 'group-test')
        cls.number_app = cls.env['connect.telnyx.number'].get_number_app()
        cls.number_app.with_context(skip_telnyx_sync=True).write(
            {'sid': 'number-app-test'})
        cls.Assistant = cls.env['connect.telnyx.ai_assistant'].with_context(
            skip_telnyx_ai_sync=True)
        cls.assistant = cls.Assistant.create({
            'name': 'Support Agent',
            'instructions': 'Help the caller.',
            'sid': 'assistant-test',
        })


@tagged('at_install', '-post_install')
class TestTelnyxAIAssistant(TelnyxAssistantCommon):

    def test_create_and_update_reuse_number_app_on_single_profile_account(self):
        self.assistant.sid = False
        paths = []

        def api_response(_settings, method, path, payload):
            self.assertEqual(method, 'POST')
            paths.append(path)
            app_id = payload['telephony_settings'].get('default_texml_app_id')
            if app_id != self.number_app.sid:
                raise ValidationError(
                    'HTTP 403: 10039 Account Level Limit Reached')
            return {'data': {'id': 'new-assistant'}}

        with patch.object(Settings, '_telnyx_api_request', autospec=True,
                          side_effect=api_response):
            self.assistant.action_push_to_telnyx()
            self.assistant.action_push_to_telnyx()
        self.assertEqual(paths, ['ai/assistants', 'ai/assistants/new-assistant'])

    def test_publish_requires_confirmation_for_the_expected_assistant(self):
        for response in ({}, {'data': []}, {'id': 'another'},
                         {'data': {'id': self.assistant.sid}, 'errors': ['partial']},
                         {'data': {'version_id': 'next', 'errors': ['partial']}}):
            with self.subTest(response=response), patch.object(Settings, '_telnyx_api_request', return_value=response):
                with self.assertRaises(ValidationError):
                    self.assistant.action_push_to_telnyx()
                self.assertEqual(self.assistant.sid, 'assistant-test')
                self.assertFalse(self.assistant.last_sync_at)
        self.assistant.sid = False
        with patch.object(Settings, '_telnyx_api_request', return_value={'version_id': 'new'}):
            with self.assertRaises(ValidationError):
                self.assistant.action_push_to_telnyx()
        self.assertFalse(self.assistant.sid)

    def test_sync_restores_number_app_without_phone_numbers(self):
        self.number_app.unlink()
        numbers = self.env['connect.telnyx.number']
        self.assertFalse(numbers.get_number_app(create_if_missing=False))
        client = MagicMock()
        client.texml_applications.create.side_effect = self._create_application
        with patch.object(type(self.env['connect.settings']), '_get_telnyx_client', return_value=client), \
                patch.object(type(self.env['connect.settings']), '_ensure_telnyx_outbound_voice_profile',
                             return_value='existing-profile'):
            self.env['connect.telnyx.texml'].sync()
        self.assertEqual(numbers.get_number_app(create_if_missing=False).sid, 'restored-app')
        client.phone_numbers.list.assert_not_called()

    def test_missing_number_app_id_stops_publish_before_remote_writes(self):
        self.number_app.with_context(skip_telnyx_sync=True).write({'sid': False})
        self.assistant.sid = False
        with patch.object(Settings, '_telnyx_api_request') as request:
            with self.assertRaisesRegex(ValidationError, 'Number Calls'):
                self.assistant.action_push_to_telnyx()
        request.assert_not_called()

    def test_remote_payload_has_safe_defaults_and_tools(self):
        payload = self.assistant._remote_payload()
        self.assertEqual(payload['enabled_features'], ['telephony'])
        self.assertEqual(payload['tools'][0], {
            'type': 'hangup', 'hangup': {}})
        self.assertFalse(
            payload['telephony_settings']['recording_settings']['enabled'])
        tool_names = [
            item.get('webhook', {}).get('name') for item in payload['tools']
        ]
        self.assertIn('lookup_contact', tool_names)
        self.assertIn('add_contact_note', tool_names)
        self.assertIn('register_call_request', tool_names)
        self.assertNotIn('upsert_crm_lead', tool_names)
        webhook = next(
            item['webhook'] for item in payload['tools']
            if item.get('webhook', {}).get('name') == 'lookup_contact')
        self.assertEqual(
            webhook['headers'][0]['value'], self.assistant.tool_token)
        self.assertNotIn('phone', webhook['body_parameters']['properties'])
        self.assertIn('Odoo receptionist policy', payload['instructions'])
        self.assertIn('register a request', payload['instructions'])
        self.assertIn(
            'If a transfer does not connect', payload['instructions'])
        self.assertIn('How to speak', payload['instructions'])
        self.assertIn(
            'at most two short sentences', payload['instructions'])
        self.assertIn(
            'Never repeat a sentence you already said',
            payload['instructions'])
        for variable in (
            'conversation_language_name',
            'conversation_language',
            'conversation_language_source',
            'language_switch_allowed',
        ):
            self.assertIn('{{%s}}' % variable, payload['instructions'])
        self.assertEqual(payload['greeting'], '{{odoo_initial_greeting}}')
        self.assertEqual(
            payload['dynamic_variables']['conversation_language'], 'en-US')
        self.assertTrue(
            payload['dynamic_variables']['odoo_initial_greeting'])
        self.assertEqual(payload['transcription'], {
            'model': 'deepgram/nova-3',
            'language': 'auto',
        })
        self.assertEqual(payload['voice_settings'], {
            'voice': self.assistant.voice,
            'voice_speed': 1.0,
            'language_boost': None,
            'expressive_mode': False,
        })
        self.assertEqual(payload['dynamic_variables_webhook_timeout_ms'], 5000)

    def test_remote_payload_publishes_voice_controls(self):
        self.assistant.with_context(skip_telnyx_ai_sync=True).write({
            'voice': 'Telnyx.Ultra.callie',
            'language_boost': 'auto',
            'expressive_mode': True,
        })

        self.assertEqual(self.assistant._remote_payload()['voice_settings'], {
            'voice': 'Telnyx.Ultra.callie',
            'voice_speed': 1.0,
            'language_boost': 'auto',
            'expressive_mode': True,
        })

    def test_published_model_and_voice_can_change_but_not_clear(self):
        assistant = self.assistant.with_context(skip_telnyx_ai_sync=True)
        assistant.model = 'openai/gpt-4o'
        for name in ('model', 'voice', 'transcription_model'):
            for value in (False, '', ' '):
                with self.subTest(name=name, value=value), self.assertRaisesRegex(
                        ValidationError, 'published assistant'):
                    assistant.write({name: value})
        assistant.write({'model': 'openai/gpt-4.1', 'voice': 'Telnyx.Ultra.callie'})
        self.assertEqual(assistant.model, 'openai/gpt-4.1')

        # A setting that was never published can stay empty on save.
        other = self.Assistant.create({'name': 'Provider defaults', 'sid': 'assistant-defaults'})
        other.write({'model': False, 'name': 'Renamed'})
        # Mirroring the remote record and detaching it replace the ID as well.
        assistant.write({'sid': False, 'model': False, 'voice': False})
        self.assertFalse(assistant.model or assistant.voice)

        draft = assistant.copy()
        self.assertFalse(draft.sid)
        draft.write({'model': 'openai/gpt-4o', 'voice': 'Telnyx.Ultra.callie'})
        draft.write({'model': False, 'voice': False, 'transcription_model': False})
        payload = draft._remote_payload()
        self.assertNotIn('model', payload)
        self.assertNotIn('voice_settings', payload)

    def test_cleared_language_hints_are_reset_in_telnyx(self):
        assistant = self.assistant.with_context(skip_telnyx_ai_sync=True)
        assistant.write({'language_boost': 'Polish', 'transcription_language': 'pl'})
        assistant.write({'language_boost': False, 'transcription_language': False})
        payload = assistant._remote_payload()
        self.assertIsNone(payload['voice_settings']['language_boost'])
        self.assertEqual(payload['transcription'], {'model': 'deepgram/nova-3', 'language': None})

    def test_remote_values_read_voice_controls(self):
        values = self.Assistant._remote_values({
            'id': 'assistant-remote',
            'name': 'Remote Agent',
            'instructions': 'Help.',
            'voice_settings': {
                'voice': 'Telnyx.Ultra.callie',
                'voice_speed': 0.9,
                'language_boost': 'Polish',
                'expressive_mode': True,
            },
        }, imported=True)

        self.assertEqual(values['language_boost'], 'Polish')
        self.assertTrue(values['expressive_mode'])
        self.assertEqual(values['voice_speed'], 0.9)

    def test_voice_speed_outside_supported_range_is_rejected(self):
        for speed in (2.0, 0.25):
            with self.assertRaises(ValidationError):
                self.assistant.with_context(skip_telnyx_ai_sync=True).write(
                    {'voice_speed': speed})

        for speed in (0.5, 1.5):
            self.assistant.with_context(skip_telnyx_ai_sync=True).write(
                {'voice_speed': speed})
            self.assertEqual(self.assistant.voice_speed, speed)

    def test_remote_voice_speed_is_clamped(self):
        values = self.Assistant._remote_values({
            'id': 'assistant-remote',
            'name': 'Remote Agent',
            'instructions': 'Help.',
            'voice_settings': {
                'voice': 'Telnyx.Ultra.callie',
                'voice_speed': 2.0,
            },
        })

        self.assertEqual(values['voice_speed'], 1.5)

    def test_unique_contact_supplies_language_and_localized_greeting(self):
        partner = self.env['res.partner'].create({
            'name': 'Language Caller',
            'phone': '+15550007777',
            'lang': 'en_US',
        })
        values = self.assistant._partner_values(partner, match_count=1)
        self.assertEqual(values['customer_language'], 'en_US')
        self.assertEqual(values['conversation_language'], 'en-US')
        self.assertEqual(values['conversation_language_code'], 'en')
        self.assertEqual(values['conversation_language_source'], 'contact')
        self.assertTrue(values['language_switch_allowed'])
        self.assertIn(partner.display_name, values['odoo_initial_greeting'])
        self.assertIn('Am I speaking with', values['odoo_initial_greeting'])

    def test_fixed_language_ignores_contact_language_switching(self):
        partner = self.env['res.partner'].create({
            'name': 'Fixed Language Caller',
            'phone': '+15550007778',
            'lang': 'en_US',
        })
        self.assistant.with_context(skip_telnyx_ai_sync=True).language_mode = (
            'fixed')
        values = self.assistant._partner_values(partner, match_count=1)
        self.assertEqual(values['conversation_language_source'], 'agent')
        self.assertFalse(values['language_switch_allowed'])

    def test_automatic_language_uses_agent_greeting_as_fallback(self):
        self.assistant.with_context(skip_telnyx_ai_sync=True).language_mode = (
            'automatic')
        values = self.assistant._partner_values(
            self.env['res.partner'], match_count=0)
        self.assertEqual(values['conversation_language_source'], 'automatic')
        self.assertTrue(values['language_switch_allowed'])
        self.assertEqual(values['odoo_initial_greeting'], self.assistant.greeting)

    def test_edited_greeting_is_spoken_in_the_agent_language(self):
        russian = self.env['res.lang']._activate_lang('ru_RU')
        assistant = self.assistant.with_context(skip_telnyx_ai_sync=True)
        assistant.write({
            'default_lang': russian.id, 'language_mode': 'fixed',
            'greeting': 'Сервис велосипедов, слушаю вас.'})
        values = assistant._partner_values(self.env['res.partner'])
        self.assertEqual(values['odoo_initial_greeting'], assistant.greeting)

    def test_company_contact_is_greeted_by_their_own_name(self):
        company = self.env['res.partner'].create({'name': 'Bike Fleet', 'is_company': True})
        person = self.env['res.partner'].create({
            'name': 'Dana Rider', 'parent_id': company.id, 'lang': 'en_US'})
        values = self.assistant._partner_values(person)
        self.assertEqual(values['customer_name'], 'Dana Rider')
        self.assertEqual(values['company_name'], 'Bike Fleet')
        self.assertNotIn('Bike Fleet', values['odoo_initial_greeting'])

    def test_imported_assistant_keeps_exactly_one_hangup_tool(self):
        """An update replaces the tool list, so omission would remove hangup."""
        imported = self.Assistant.create({
            'name': 'Imported Agent',
            'instructions': 'Imported.',
            'sid': 'assistant-imported',
            'imported': True,
        })
        tool_types = [item['type'] for item in imported._remote_payload()['tools']]
        self.assertEqual(tool_types.count('hangup'), 1)
        self.assertIn('webhook', tool_types)

    def test_push_retries_with_a_known_voice_when_telnyx_rejects_it(self):
        from odoo.addons.connect_telnyx.models.ai_assistant import DEFAULT_VOICE
        self.assistant.with_context(skip_telnyx_ai_sync=True).write(
            {
                'voice': 'Telnyx.Ultra.deleted-voice',
                'language_boost': 'auto',
                'expressive_mode': True,
            })
        voices = []

        def api_response(_settings, method, path, **kwargs):
            payload = kwargs.get('payload') or {}
            self.assertEqual(payload['telephony_settings']['default_texml_app_id'], self.number_app.sid)
            voice = (payload.get('voice_settings') or {}).get('voice')
            voices.append(voice)
            if voice != DEFAULT_VOICE:
                raise ValidationError(
                    'Telnyx API returned HTTP 400: Voice `{}` not found. '
                    'Ensure the voice ID is valid.'.format(voice))
            return {'data': {'id': self.assistant.sid, 'name': 'Support Agent',
                             'instructions': 'Help the caller.'}}

        with patch.object(Settings, '_telnyx_api_request', autospec=True,
                          side_effect=api_response), patch.object(
                              CoreSettings, 'connect_notify', autospec=True):
            self.assistant._update_remote()
        self.assertEqual(
            voices, ['Telnyx.Ultra.deleted-voice', DEFAULT_VOICE])
        self.assertEqual(self.assistant.voice, DEFAULT_VOICE)
        self.assertFalse(self.assistant.language_boost)
        self.assertFalse(self.assistant.expressive_mode)

    def test_number_renders_ai_assistant_texml(self):
        number = self.env['connect.telnyx.number'].create({
            'phone_number': '+15550001111',
            'sid': 'number-test',
            'destination': 'ai_assistant',
            'ai_assistant': self.assistant.id,
        })
        xml = number._render()
        self.assertIn('<Connect>', xml)
        self.assertIn('<AIAssistant id="assistant-test"', xml)

        self.assistant.active = False
        self.assertIn('<Hangup', number._render())
        response = MagicMock()
        self.assistant._append_texml_assistant(response)
        response.append.assert_not_called()
        self.assistant.active = True
        self.assertIn('<AIAssistant id="assistant-test"', number._render())

    def test_extension_renders_ai_assistant_texml(self):
        extension = self.env['connect.telnyx.exten'].create({
            'number': '710',
            'dst': 'connect.telnyx.ai_assistant,{}'.format(self.assistant.id),
        })
        self.assertEqual(self.assistant.exten, extension)
        xml = extension._render(request={'To': 'sip:710@test.sip.telnyx.com'})
        self.assertIn('<AIAssistant id="assistant-test"', xml)

    def test_domain_routes_internal_sip_call_to_assistant_extension(self):
        self.env['connect.telnyx.exten'].create({
            'number': '711',
            'dst': 'connect.telnyx.ai_assistant,{}'.format(self.assistant.id),
        })
        request = {
            'To': 'sip:711@{}'.format(self.domain.domain_name),
            'From': 'sip:caller@sip.telnyx.com',
            'CallSid': 'assistant-extension-call',
            'CallStatus': 'initiated',
        }
        with patch.object(
                type(self.env['connect.call']), '_on_telnyx_call_status',
                autospec=True):
            xml = self.domain._route_call(request)
        self.assertIn('<AIAssistant id="assistant-test"', xml)

    def test_turn_taking_settings_are_published(self):
        payload = self.assistant._remote_payload()
        interruption = payload['interruption_settings']
        self.assertTrue(interruption['enable'])
        self.assertFalse(interruption['disable_greeting_interruption'])
        speaking = interruption['start_speaking_plan']
        self.assertEqual(speaking['wait_seconds'], 0.4)
        self.assertEqual(speaking['transcription_endpointing_plan'], {
            'on_punctuation_seconds': 0.3,
            'on_no_punctuation_seconds': 1.0,
            'on_number_seconds': 0.6,
        })

        with self.assertRaises(ValidationError):
            self.assistant.with_context(skip_telnyx_ai_sync=True).write(
                {'endpointing_no_punctuation_secs': -1})

    def test_remote_values_read_turn_taking_settings(self):
        values = self.Assistant._remote_values({
            'id': 'assistant-remote',
            'name': 'Remote Agent',
            'instructions': 'Help.',
            'interruption_settings': {
                'enable': False,
                'disable_greeting_interruption': True,
                'start_speaking_plan': {
                    'wait_seconds': 0.1,
                    'transcription_endpointing_plan': {
                        'on_punctuation_seconds': 0.1,
                        'on_no_punctuation_seconds': 0.1,
                        'on_number_seconds': 0.1,
                    },
                },
            },
        })

        self.assertFalse(values['allow_interruptions'])
        self.assertTrue(values['protect_greeting'])
        self.assertEqual(values['start_speaking_wait_secs'], 0.1)
        self.assertEqual(values['endpointing_no_punctuation_secs'], 0.1)
        missing = self.Assistant._remote_values({'id': 'assistant-remote', 'name': 'Remote Agent'})
        self.assertEqual(missing['endpointing_punctuation_secs'], 0.3)
        self.assertEqual(missing['endpointing_no_punctuation_secs'], 1.0)
        self.assertEqual(missing['endpointing_number_secs'], 0.6)

    def test_caller_silence_timeout_is_published(self):
        payload = self.assistant._remote_payload()
        self.assertEqual(
            payload['telephony_settings']['user_idle_timeout_secs'], 60)

        self.assistant.with_context(skip_telnyx_ai_sync=True).write(
            {'user_idle_timeout_secs': 0})
        payload = self.assistant._remote_payload()
        self.assertIsNone(
            payload['telephony_settings']['user_idle_timeout_secs'])

        with self.assertRaises(ValidationError):
            self.assistant.with_context(skip_telnyx_ai_sync=True).write(
                {'user_idle_timeout_secs': 5})

    def _conversation_ended_params(self, reason):
        return {
            'CallSid': 'v3:ai-conversation-call',
            'From': '+15550008888',
            'To': '+15550009999',
            'CallStatus': 'conversation_ended',
            'Reason': reason,
            'ConversationId': 'conversation-test',
            'DurationSec': '1',
            'TtsProvider': 'telnyx',
            'TtsModelId': 'Ultra',
            'TtsVoiceId': 'voice-test',
        }

    def test_late_ai_failure_preserves_completed_ledger_and_closes_tools(self):
        calls = self.env['connect.call']
        params = self._conversation_ended_params('greeting_error')
        self.assertFalse(calls._on_telnyx_call_status(params))
        channels = self.env['connect.channel']
        self.assertFalse(channels.search([('sid', '=', params['CallSid'])]))
        call = calls.create({
            'caller': params['From'], 'called': params['To'], 'direction': 'incoming',
            'status': 'completed', 'duration': 29, 'telnyx_call_sid': params['CallSid'],
            'telnyx_ai_assistant': self.assistant.id,
        })
        leg = channels.create({'call': call.id, 'sid': params['CallSid'],
                               'status': 'completed', 'duration': 29})
        child = channels.create({'call': call.id, 'sid': 'child-voice', 'parent_channel': leg.id})
        self.assertFalse(calls._on_telnyx_call_status(dict(params, CallSid=child.sid)))
        self.assertFalse(call.has_error)
        self.assertEqual(calls._on_telnyx_call_status(dict(params, ConversationId='')), call.id)
        self.assertEqual(calls._on_telnyx_call_status(dict(params, CallStatus='conversation_created')), call.id)
        self.assertEqual(call.telnyx_ai_conversation_id, 'conversation-test')
        self.assertTrue(call.sudo().telnyx_ai_ended_at)
        self.assertEqual(call.error_code, 'greeting_error')
        self.assertEqual((call.status, call.duration), ('completed', 29))
        self.assertEqual((leg.status, leg.duration), ('completed', 29))
        with self.assertRaises(AccessError):
            call.sudo().write({'telnyx_ai_ended_at': False})
        with self.assertRaises(AccessError):
            calls.with_context(default_telnyx_ai_ended_at=False).create({})

    def test_analysis_event_does_not_change_a_transferred_call(self):
        # Telnyx reports the analysis minutes after the assistant left the
        # line, while the caller may still be talking to an employee.
        calls = self.env['connect.call']
        root = {'CallSid': 'v3:analyzed-root', 'From': '+15550008888', 'To': '+15550009999'}
        event = {'CallSid': root['CallSid'], 'CallStatus': 'analyzed', 'ConversationId': 'analyzed-chat',
                 'ConversationInsights': '[]', 'Recordings': '[]'}
        self.assertFalse(calls._on_telnyx_call_status(event))
        self.assertFalse(self.env['connect.channel'].search([('sid', '=', root['CallSid'])]))
        call = calls.browse(calls._on_telnyx_call_status(
            dict(root, CallStatus='in-progress', Direction='inbound')))
        calls._on_telnyx_call_status(dict(root, CallStatus='conversation_ended', Reason='normal',
                                          ConversationId='analyzed-chat'))
        self.assertEqual(calls._on_telnyx_call_status(event), call.id)
        self.assertEqual((call.status, call.channels.status), ('in-progress', 'in-progress'))
        calls._on_telnyx_call_status(dict(root, CallStatus='completed', CallDuration='900'))
        self.assertEqual(calls._on_telnyx_call_status(event), call.id)
        self.assertEqual((call.status, call.duration), ('completed', 900))

    def test_failed_ai_conversation_marks_the_call_with_an_error(self):
        call = self.env['connect.call'].create({
            'caller': '+15550008888',
            'called': '+15550009999',
            'direction': 'incoming',
            'status': 'answered',
        })
        channel = self.env['connect.channel'].create({
            'sid': 'v3:ai-conversation-call',
            'call': call.id,
            'status': 'answered',
        })

        with patch.object(
                type(self.env['connect.channel']), 'process_channel_event',
                autospec=True, return_value=channel):
            self.env['connect.call']._on_telnyx_call_status(
                self._conversation_ended_params('greeting_error'))

        self.assertTrue(call.has_error)
        self.assertEqual(call.error_code, 'greeting_error')
        self.assertIn('greeting audio', call.error_message)
        self.assertIn('telnyx Ultra voice-test', call.error_message)
        self.assertEqual(call.telnyx_ai_conversation_id, 'conversation-test')

    def test_normal_ai_conversation_end_is_not_an_error(self):
        call = self.env['connect.call'].create({
            'caller': '+15550008888',
            'called': '+15550009999',
            'direction': 'incoming',
            'status': 'answered',
        })
        channel = self.env['connect.channel'].create({
            'sid': 'v3:ai-conversation-call',
            'call': call.id,
            'status': 'answered',
        })

        with patch.object(
                type(self.env['connect.channel']), 'process_channel_event',
                autospec=True, return_value=channel):
            self.env['connect.call']._on_telnyx_call_status(
                self._conversation_ended_params('user_hangup'))

        self.assertFalse(call.has_error)
        self.assertFalse(call.error_code)

    def test_unknown_ai_failure_reason_is_reported_verbatim(self):
        error = self.env['connect.call']._telnyx_ai_conversation_error(
            self._conversation_ended_params('llm_failure'))

        self.assertEqual(error['error_code'], 'llm_failure')
        self.assertIn('llm_failure', error['error_message'])

    def test_sync_pushes_local_assistants_without_remote_import(self):
        assistant_model = type(self.env['connect.telnyx.ai_assistant'])
        with patch.object(
                assistant_model, '_update_remote', autospec=True,
                return_value=True) as update_mock, patch.object(
                    Settings, '_telnyx_api_request', autospec=True
                ) as request_mock:
            self.env['connect.telnyx.ai_assistant'].sync()
        self.assertTrue(update_mock.called)
        request_mock.assert_not_called()

    def test_summary_instructions_edit_recreates_insight(self):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('telnyx_ai_summary_insight_id', 'insight-old')
        settings.set_param('telnyx_ai_summary_group_id', 'group-test')
        calls = []

        def api_response(_settings, method, path, **kwargs):
            calls.append((method, path, kwargs.get('payload')))
            if method == 'POST' and path == 'ai/conversations/insights':
                return {'data': {'id': 'insight-new'}}
            return {}

        with patch.object(
                Settings, '_telnyx_api_request', autospec=True,
                side_effect=api_response):
            settings.set_param(
                'telnyx_ai_summary_instructions', 'Summarize in Polish.')

        self.assertIn(
            ('DELETE', 'ai/conversations/insights/insight-old', None), calls)
        create_call = next(
            call for call in calls
            if call[0] == 'POST' and call[1] == 'ai/conversations/insights')
        self.assertEqual(
            create_call[2]['instructions'], 'Summarize in Polish.')
        self.assertIn(
            ('POST',
             'ai/conversations/insight-groups/group-test/insights/'
             'insight-new/assign',
             None),
            calls)
        # The group is reused, only the insight is rebuilt.
        self.assertFalse([
            call for call in calls
            if call[1] == 'ai/conversations/insight-groups'])
        self.assertEqual(
            settings.get_param('telnyx_ai_summary_insight_id'), 'insight-new')

    def test_summary_instructions_edit_without_insight_skips_api(self):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('telnyx_ai_summary_insight_id', False)

        with patch.object(
                Settings, '_telnyx_api_request', autospec=True
        ) as request_mock:
            settings.set_param(
                'telnyx_ai_summary_instructions', 'Summarize in German.')

        request_mock.assert_not_called()
        self.assertEqual(
            settings.get_param('telnyx_ai_summary_instructions'),
            'Summarize in German.')

    def test_ensure_summary_group_uses_configured_instructions(self):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('telnyx_ai_summary_insight_id', False)
        settings.set_param('telnyx_ai_summary_group_id', 'group-test')
        # No insight is published, so this write does not call Telnyx.
        settings.set_param(
            'telnyx_ai_summary_instructions', 'Report the agreed next step.')
        payloads = []

        def api_response(_settings, method, path, **kwargs):
            payloads.append((method, path, kwargs.get('payload')))
            if method == 'POST' and path == 'ai/conversations/insights':
                return {'data': {'id': 'insight-fresh'}}
            return {}

        with patch.object(
                Settings, '_telnyx_api_request', autospec=True,
                side_effect=api_response):
            group_id = self.env[
                'connect.telnyx.ai_assistant']._ensure_summary_group()

        self.assertEqual(group_id, 'group-test')
        create_call = next(
            call for call in payloads
            if call[0] == 'POST' and call[1] == 'ai/conversations/insights')
        self.assertEqual(
            create_call[2]['instructions'], 'Report the agreed next step.')

    def test_sync_push_failure_notification_is_sticky(self):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('telnyx_ai_summary_insight_id', 'insight-test')
        settings.set_param('telnyx_ai_summary_group_id', 'group-test')
        assistant_model = type(self.env['connect.telnyx.ai_assistant'])
        settings_model = type(self.env['connect.settings'])
        with patch.object(
                    assistant_model, '_update_remote', autospec=True,
                    side_effect=RuntimeError('<b>Unsupported</b> model')), patch.object(
                        settings_model, 'connect_notify', autospec=True
                    ) as notify_mock:
            self.env['connect.telnyx.ai_assistant'].sync()

        warning_call = next(
            call for call in notify_mock.call_args_list
            if call.kwargs.get('title') == 'AI Assistant Sync Warning'
        )
        self.assertTrue(warning_call.kwargs.get('sticky'))
        self.assertIn('&lt;b&gt;Unsupported', warning_call.args[1])

    def test_create_respects_auto_sync_disabled(self):
        settings = self.env['connect.settings'].sudo()
        original = settings.get_param('telnyx_auto_sync')
        settings.set_param('telnyx_auto_sync', False)
        try:
            with patch.object(
                    Settings, '_telnyx_api_request', autospec=True
            ) as request_mock:
                assistant = self.env['connect.telnyx.ai_assistant'].create({
                    'name': 'Local Draft Agent',
                    'instructions': 'Stay local.',
                })
        finally:
            settings.set_param('telnyx_auto_sync', original)
        self.assertFalse(assistant.sid)
        request_mock.assert_not_called()

    def test_open_ai_call_wizard_rechecks_archived_caller_id(self):
        caller = self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+15550009999', 'friendly_name': 'Former caller'})
        wizard = self.env['connect.telnyx.ai_call_wizard'].create({
            'assistant': self.assistant.id, 'caller_id': caller.id, 'to_number': '+12025550138'})
        caller.with_context(telnyx_caller_inventory=_INVENTORY).write({'active': False, 'is_default': False})
        with patch.object(Settings, '_telnyx_api_request') as request:
            with self.assertRaisesRegex(ValidationError, 'caller ID'):
                wizard.action_call()
            request.assert_not_called()
        self.assertTrue(wizard.exists())

    def test_ai_call_wizard_replay_does_not_redial(self):
        caller = self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+15550009999', 'friendly_name': 'Test caller'})
        wizard = self.env['connect.telnyx.ai_call_wizard'].create({
            'assistant': self.assistant.id, 'caller_id': caller.id, 'to_number': '+12025550136'})
        try:
            with patch.object(Settings, '_telnyx_api_request', return_value={'call_sid': 'v3:accepted'}) as send:
                with self.assertRaises(RuntimeError), self.env.cr.savepoint():
                    wizard.action_call()
                    raise RuntimeError('Rollback after acceptance')
                with self.assertRaisesRegex(UserError, 'Check this request'):
                    wizard.action_call()
                send.assert_called_once()
        finally:
            with self.registry.cursor() as cr:
                api.Environment(cr, SUPERUSER_ID, {})['connect.telnyx.sms.dispatch'].search([
                    ('sms_uuid', '=', 'wizard:%s:%s' % (wizard._name, wizard.id))]).unlink()

    def test_ai_call_wizard_rpc_retry_reuses_confirmed_sid(self):
        from odoo import release
        if release.version_info[0] < 19:
            self.skipTest('Requires the Odoo 19 retry signal')
        from odoo.exceptions import ConcurrencyError
        from odoo.service.model import retrying

        caller = self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+15550009999', 'friendly_name': 'Test caller'})
        wizard = self.env['connect.telnyx.ai_call_wizard'].create({
            'assistant': self.assistant.id, 'caller_id': caller.id, 'to_number': '+12025550136'})
        self.registry_enter_test_mode()
        with self.registry.cursor() as cr, patch.object(
                Settings, '_telnyx_api_request', return_value={'call_sid': 'v3:retry-ai'}) as send:
            env = api.Environment(cr, self.env.uid, {})
            attempts = []

            def action():
                wizard.with_env(env).action_call()
                attempts.append(True)
                if len(attempts) == 1:
                    raise ConcurrencyError('Concurrent callback')

            retrying(action, env)
            send.assert_called_once()
            leg = env['connect.channel'].search([('sid', '=', 'v3:retry-ai')]).ensure_one()
            self.assertEqual(leg.call.telnyx_ai_assistant, self.assistant)
            self.assertEqual(len(attempts), 2)

    def test_ai_call_wizard_rejects_errors_alongside_sid(self):
        caller = self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+15550009999', 'friendly_name': 'Test caller'})
        for nested in (True, False):
            wizard = self.env['connect.telnyx.ai_call_wizard'].create({
                'assistant': self.assistant.id, 'caller_id': caller.id, 'to_number': '+12025550136'})
            response = {'data': {'call_sid': 'v3:refused'}}
            (response['data'] if nested else response)['error'] = 'refused'
            try:
                with patch.object(Settings, '_telnyx_api_request', return_value=response) as send:
                    with self.assertRaisesRegex(ValidationError, 'not confirmed'):
                        wizard.action_call()
                    with self.assertRaisesRegex(UserError, 'Check this request'):
                        wizard.action_call()
                    send.assert_called_once()
                self.assertFalse(self.env['connect.channel'].search([('sid', '=', 'v3:refused')]))
                self.assertFalse(self.env['connect.call'].search([('telnyx_call_sid', '=', 'v3:refused')]))
            finally:
                with self.registry.cursor() as cr:
                    api.Environment(cr, SUPERUSER_ID, {})['connect.telnyx.sms.dispatch'].search([
                        ('sms_uuid', '=', 'wizard:%s:%s' % (wizard._name, wizard.id))]).unlink()

    def test_ai_call_wizard_uses_texml_connection_endpoint(self):
        # The wizard dials through the number application, whatever
        # applications the database already contains.
        number_app = self.env['connect.telnyx.number'].get_number_app()
        number_app.with_context(skip_telnyx_sync=True).write(
            {'sid': 'texml-connection-test'})
        caller_id = self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+15550009999',
            'friendly_name': 'Test caller',
        })
        partner = self.env['res.partner'].create({
            'name': 'AI Callee', 'phone': '+12025550188'})
        wizard = self.env['connect.telnyx.ai_call_wizard'].create({
            'assistant': self.assistant.id,
            'caller_id': caller_id.id,
            'to_number': '+44 (0)20 7946 0958',
            'partner': partner.id,
        })
        with patch.object(Settings, '_telnyx_api_request') as send:
            with self.assertRaises(ValidationError):
                wizard.action_call()
            send.assert_not_called()
        # Ten digits are not a number in this country and must not reach another one.
        self.env.company.country_id = self.env.ref('base.pl')
        wizard.to_number = '(202) 555-0188'
        with patch.object(Settings, '_telnyx_api_request') as send:
            with self.assertRaises(ValidationError):
                wizard.action_call()
            send.assert_not_called()
        self.env.company.country_id = self.env.ref('base.us')
        for local in ('1 (202) 555-0188', '(202) 555-0188'):
            self.assertEqual(wizard._local_number(local), '+12025550188')
        wizard.to_number = '(202) 555-0188'

        def api_response(_settings, method, path, **kwargs):
            self.assertEqual(method, 'POST')
            self.assertEqual(path, 'texml/ai_calls/texml-connection-test')
            self.assertEqual(kwargs['payload']['From'], caller_id.number)
            self.assertEqual(kwargs['payload']['To'], '+12025550188')
            self.assertEqual(
                kwargs['payload']['AIAssistantId'], self.assistant.sid)
            variables = kwargs['payload']['AIAssistantDynamicVariables']
            self.assertEqual(variables['customer_name'], partner.display_name)
            self.assertEqual(variables['conversation_language'], 'en-US')
            self.assertIn(partner.display_name,
                          variables['odoo_initial_greeting'])
            self.env['connect.call']._on_telnyx_call_status({
                'CallSid': 'v3:test-ai-call', 'Direction': 'outbound-api', 'CallStatus': 'initiated',
                'From': caller_id.number, 'To': kwargs['payload']['To']})
            return {'call_sid': 'v3:test-ai-call'}

        with patch.object(
                Settings, '_telnyx_api_request', autospec=True,
                side_effect=api_response) as send:
            wizard.with_context(default_parent_sid='unrelated').action_call()
            send.assert_called_once()
        channel = self.env['connect.channel'].search([
            ('sid', '=', 'v3:test-ai-call')])
        self.assertEqual(len(channel), 1)
        self.assertEqual(channel.telnyx_api_sid, channel.sid)
        calls = self.env['connect.call'].search([('telnyx_call_sid', '=', channel.sid)])
        self.assertEqual(calls, channel.call)
        self.assertEqual(calls.partner, partner)
        self.assertEqual(calls.telnyx_ai_assistant, self.assistant)
        self.assertEqual(calls.routing_company_id, self.env.company)
        self.assertEqual(channel.called, '+12025550188')
        self.assertFalse(channel.parent_sid)
        self.assertEqual(channel.telnyx_origin_company_id, self.env.company)
        self.assertFalse(wizard.exists())

    def test_contact_tool_is_allowlisted(self):
        partner = self.env['res.partner'].create({
            'name': 'AI Caller', 'phone': '+15550002222'})
        result = self.assistant._execute_tool(
            'lookup_contact', {'phone': '+15550002222'})
        self.assertTrue(result['found'])
        self.assertEqual(result['partner_id'], partner.id)
        result = self.assistant._execute_tool(
            'add_contact_note', {
                'phone': '+15550002222', 'note': 'Requested a callback.'})
        self.assertTrue(result['ok'])
        self.assertTrue(partner.message_ids)
        with self.assertRaises(ValidationError):
            self.assistant._execute_tool(
                'add_contact_note', {'phone': '+15550002222', 'note': ' '})

    def test_agent_can_register_a_qualified_call_request(self):
        call = self.env['connect.call'].create({
            'caller': '+15550005555',
            'called': '+15550001111',
            'status': 'in-progress',
            'direction': 'incoming',
        })
        self.env['connect.channel'].create({
            'sid': 'v3:request-call',
            'call': call.id,
            'caller': '+15550005555',
            'called': '+15550001111',
            'status': 'in-progress',
            'technical_direction': 'inbound',
        })
        result = self.assistant._execute_tool(
            'register_call_request', {
                'title': 'Pricing request',
                'summary': 'Caller needs a quote for ten seats.',
                'requested_action': 'Sales should call back tomorrow.',
            }, call_control_id='v3:request-call')
        self.assertTrue(result['ok'])
        self.assertEqual(result['call_id'], call.id)
        self.assertTrue(call.message_ids.filtered(
            lambda message: 'Pricing request' in (message.body or '')))
        body = call.message_ids.filtered(lambda message: 'Pricing request' in (message.body or '')).body
        self.assertIn('<strong>Pricing request</strong>', body)
        self.assertNotIn('&lt;strong', body)
        self.assistant._execute_tool('register_call_request', {
            'title': 'Injected <b>title</b>', 'summary': 'Plain summary.',
        }, call_control_id='v3:request-call')
        injected = call.message_ids.filtered(lambda message: 'Plain summary.' in (message.body or '')).body
        self.assertIn('&lt;b&gt;title', injected)
        self.assertNotIn('<b>title', injected)

    def test_answered_dial_blocks_voice_tools_before_conversation_end(self):
        call = self.env['connect.call'].create({
            'caller': '+12025550129', 'called': '+12025550112', 'direction': 'incoming',
            'status': 'in-progress', 'routing_company_id': self.env.company.id,
            'telnyx_call_sid': 'tool-caller', 'telnyx_ai_assistant': self.assistant.id})
        root = self.env['connect.channel'].create({
            'sid': call.telnyx_call_sid, 'call': call.id, 'caller': call.caller, 'called': call.called,
            'technical_direction': 'inbound', 'status': 'in-progress'})
        event = {'CallSid': 'tool-employee', 'ParentCallSid': root.sid, 'Direction': 'outbound-dial',
                 'From': call.caller, 'To': 'sip:employee@example.test'}
        call._on_telnyx_call_status(dict(event, CallStatus='ringing'))
        self.assertEqual(self.assistant._voice_tool_call(root.sid), call)
        for _ in range(2):
            call._on_telnyx_call_status(dict(event, CallStatus='in-progress'))
            self.assertEqual(root.status, 'in-progress')
            self.assertFalse(call.answered_user)
            self.assertFalse(call.telnyx_ai_ended_at)
            self.assertFalse(self.assistant._voice_tool_call(root.sid))
            self.assertFalse(self.assistant._voice_tool_call(event['CallSid']))
        # The SIP leg hangs up before the caller. An unmapped endpoint
        # leaves answered_user empty, but must not reopen the voice tools.
        for _ in range(2):
            call._on_telnyx_call_status(dict(event, CallStatus='completed'))
            self.assertEqual(root.status, 'in-progress')
            self.assertEqual(call.status, 'completed')
            self.assertFalse(call.answered_user)
            self.assertFalse(self.assistant._voice_tool_call(root.sid))

    def test_voice_note_history_cannot_be_replaced_by_a_client(self):
        calls = self.env['connect.call']
        with self.assertRaises(AccessError):
            calls.with_context(default_telnyx_ai_note_keys=['injected']).create({'caller': '+12025550188'})
        call = calls.create({'caller': '+12025550188'})
        with self.assertRaises(AccessError):
            call.with_context(telnyx_tool_internal=True).write({'telnyx_ai_note_keys': []})

    def test_contact_lookup_rejects_duplicate_phone_numbers(self):
        self.env['res.partner'].create({
            'name': 'First Caller', 'phone': '+15550006666'})
        self.env['res.partner'].create({
            'name': 'Second Caller', 'mobile': '+15550006666'})
        partner, match_count = self.assistant._strict_partner_match(
            '+15550006666')
        self.assertFalse(partner)
        self.assertEqual(match_count, 2)
        result = self.assistant._execute_tool(
            'lookup_contact', {'phone': '+15550006666'})
        self.assertFalse(result['found'])
        self.assertTrue(result['ambiguous'])
        self.assertEqual(result['match_count'], 2)

    def test_outgoing_call_keeps_the_selected_contact_on_a_shared_number(self):
        company = self.env.company
        selected, other = self.env['res.partner'].create([
            {'name': name, 'phone': '+12025550166'} for name in ('Selected Buyer', 'Colleague')])
        call = self.env['connect.call'].create({
            'caller': '+12025550167', 'called': '+12025550166', 'direction': 'outgoing',
            'status': 'in-progress', 'routing_company_id': company.id, 'partner': selected.id})
        match = self.assistant._call_partner_match
        self.assertEqual(match(call.called, call), (selected, 1, False))
        # An inbound caller on a shared number remains unidentified.
        call.direction = 'incoming'
        self.assertEqual(match(call.called, call)[:2], (self.env['res.partner'], 2))
        # A contact that no longer owns the number is not a match.
        call.direction = 'outgoing'
        selected.phone = '+12025550168'
        self.assertEqual(match(call.called, call), (self.env['res.partner'], 0, True))
        self.assertTrue(other.exists())

    def test_personal_transfer_uses_registered_web_phone(self):
        manager = self._create_web_phone_user('ai_manager')
        self.assistant.with_context(skip_telnyx_ai_sync=True).write({
            'manager': manager.id,
            'receptionist_mode': 'personal',
        })
        user_model = type(self.env['connect.user'])
        with patch.object(
                user_model, '_telnyx_registration_status', autospec=True,
                return_value={
                    'registered': True,
                    'sip_registration_status': 'registered',
                }):
            targets, unavailable = self.assistant._transfer_targets()
        self.assertEqual(unavailable, [])
        self.assertEqual(targets, [{
            'name': manager.name,
            'to': 'sip:{}@sip.telnyx.com'.format(
                manager.telnyx_client_username),
        }])

    def test_offline_manager_is_not_a_transfer_target(self):
        manager = self._create_web_phone_user('ai_offline_manager')
        self.assistant.with_context(skip_telnyx_ai_sync=True).manager = manager
        user_model = type(self.env['connect.user'])
        with patch.object(
                user_model, '_telnyx_registration_status', autospec=True,
                return_value={
                    'registered': False,
                    'sip_registration_status': 'failed',
                }):
            targets, unavailable = self.assistant._transfer_targets()
        self.assertEqual(targets, [])
        self.assertEqual(unavailable, [manager.name])

    def test_company_receptionist_labels_department_targets(self):
        seller = self._create_web_phone_user('ai_sales_user')
        callflow = self.env['connect.telnyx.callflow'].create({
            'name': 'Sales',
            'ring_users': [(6, 0, seller.ids)],
        })
        self.assistant.with_context(skip_telnyx_ai_sync=True).write({
            'receptionist_mode': 'company',
            'transfer_callflows': [(6, 0, callflow.ids)],
            'check_registration_before_transfer': False,
        })
        targets, unavailable = self.assistant._transfer_targets()
        self.assertEqual(unavailable, [])
        self.assertEqual(targets, [{
            'name': 'Sales',
            'to': 'sip:{}@sip.telnyx.com'.format(
                seller.telnyx_client_username),
        }])

    def test_registration_api_error_keeps_advisory_fallback(self):
        manager = self._create_web_phone_user('ai_unknown_manager')
        user_model = type(self.env['connect.user'])
        with patch.object(
                user_model, '_telnyx_registration_status', autospec=True,
                side_effect=ValidationError('status unavailable')):
            target = manager._telnyx_transfer_target()
        self.assertEqual(target['registration'], 'unknown')
        self.assertEqual(
            target['to'], 'sip:{}@sip.telnyx.com'.format(
                manager.telnyx_client_username))

    def test_transfer_tool_is_managed_and_attached_to_assistant(self):
        manager = self._create_web_phone_user('ai_tool_manager')
        self.assistant.with_context(skip_telnyx_ai_sync=True).manager = manager
        calls = []

        def api_response(_settings, method, path, **kwargs):
            calls.append((method, path, kwargs.get('payload')))
            if (method, path) == ('POST', 'ai/tools'):
                return {'id': 'tool-transfer-test'}
            return {'data': {
                'id': self.assistant.sid,
                'version_id': 'version-test',
            }}

        with patch.object(
                Settings, '_telnyx_api_request', autospec=True,
                side_effect=api_response):
            self.assistant._update_remote()
        tool_payload = next(
            payload for method, path, payload in calls
            if (method, path) == ('POST', 'ai/tools'))
        self.assertEqual(
            tool_payload['transfer']['targets'], '{{transfer_targets}}')
        self.assertEqual(
            tool_payload['transfer']['from'], '{{telnyx_agent_target}}')
        self.assertIn(
            'confirmed identity',
            tool_payload['transfer']['warm_transfer_instructions'])
        self.assertEqual(
            tool_payload['transfer']['warm_message_delay_ms'], 2000)
        assistant_payload = next(
            payload for method, path, payload in calls
            if path == 'ai/assistants/assistant-test')
        self.assertEqual(assistant_payload['tool_ids'], ['tool-transfer-test'])

    def test_zero_warm_transfer_delay_restores_immediate_playback(self):
        self.assistant.with_context(skip_telnyx_ai_sync=True).write({
            'warm_transfer_message_delay_ms': 0,
        })
        payload = self.assistant._transfer_tool_payload()
        self.assertIsNone(payload['transfer']['warm_message_delay_ms'])

    def test_phone_pair_alone_cannot_identify_a_conversation(self):
        calls = self.env['connect.call']
        call = calls.create({
            'caller': '+15550003333', 'called': '+15550004444',
            'status': 'completed', 'direction': 'incoming',
            'telnyx_ai_conversation_id': 'existing-conversation',
        })
        self.assertFalse(calls._telnyx_find_ai_call({
            'id': 'delayed-conversation',
            'metadata': {
                'telnyx_agent_target': call.called,
                'telnyx_end_user_target': call.caller,
            },
        }))

    def test_outbound_contact_tool_uses_customer_number(self):
        customer = self.env['res.partner'].create({
            'name': 'Customer', 'phone': '+15550009991'})
        self.env['connect.channel'].create({
            'sid': 'v3:outbound-tool', 'caller': '+15550009992',
            'called': customer.phone, 'technical_direction': 'outbound-api',
            'status': 'in-progress',
        })
        result = self.assistant._execute_tool(
            'lookup_contact', {}, call_control_id='v3:outbound-tool')
        self.assertEqual(result['partner_id'], customer.id)

    def test_expired_lookup_budget_preserves_transfer_fallback(self):
        manager = self._create_web_phone_user('ai_late_manager')
        with patch.object(type(manager), '_telnyx_registration_status') as poll:
            target = manager._telnyx_transfer_target(deadline=0)
        poll.assert_not_called()
        self.assertEqual(target['registration'], 'unknown')

    def test_insight_failure_does_not_abort_account_sync(self):
        with patch.object(type(self.assistant), '_ensure_summary_group',
                          side_effect=ValidationError('AI unavailable')), patch.object(
                              type(self.env['connect.settings']), 'connect_notify') as notify:
            self.assertTrue(self.assistant.sync())
        self.assertTrue(notify.called)

    def test_conversation_sync_is_idempotent(self):
        call = self.env['connect.call'].create({
            'caller': '+15550003333',
            'called': '+15550004444',
            'status': 'completed',
            'direction': 'incoming',
        })
        self.env['connect.channel'].create({
            'sid': 'v3:test-call',
            'call': call.id,
            'caller': '+15550003333',
            'called': '+15550004444',
            'status': 'completed',
            'technical_direction': 'inbound',
        })
        conversation = {
            'id': 'conversation-test',
            'metadata': {
                'assistant_id': self.assistant.sid,
                'call_control_id': 'v3:test-call',
                'telnyx_conversation_channel': 'phone_call',
            },
        }

        def api_response(_settings, _method, path, **kwargs):
            if path.endswith('/messages'):
                return {'data': [
                    {'role': 'user', 'text': 'I need help.'},
                    {'role': 'assistant', 'text': 'I can help.'},
                ]}
            return {'data': [{
                'status': 'completed',
                'conversation_insights': [{'result': 'Issue resolved.'}],
            }]}

        with patch.object(
                Settings, '_telnyx_api_request', autospec=True,
                side_effect=api_response):
            self.env['connect.call']._telnyx_sync_ai_conversation(conversation)
            self.assertIn('Issue resolved.', call.summary)
            call.summary = 'Reviewed by a manager.'
            self.env['connect.call']._telnyx_sync_ai_conversation(conversation)
            self.assertIn('Reviewed by a manager.', call.summary)
        recordings = self.env['connect.recording'].search([
            ('sid', '=', 'conversation-test'), ('source', '=', 'telnyx-ai')])
        self.assertEqual(len(recordings), 1)
        self.assertIn('USER: I need help.', recordings.transcript)
        self.assertEqual(call.telnyx_ai_conversation_id, 'conversation-test')

    def test_archived_assistant_keeps_its_earlier_calls(self):
        calls = self.env['connect.call']
        call = calls.create({'caller': '+15550003333', 'called': '+15550004444', 'status': 'in-progress',
                             'direction': 'incoming'})
        self.env['connect.channel'].create({
            'sid': 'v3:archived', 'call': call.id, 'status': 'in-progress', 'technical_direction': 'inbound'})
        self.assistant.active = False
        self.assertEqual(calls._telnyx_link_ai_conversation({
            'assistant_id': self.assistant.sid, 'call_control_id': 'v3:archived',
            'conversation_id': 'archived-chat'}), call)
        self.assertEqual(call.telnyx_ai_assistant, self.assistant)
        with patch.object(Settings, '_telnyx_api_request', return_value={'data': []}):
            # Some provider responses omit the assistant ID.
            for metadata in ({'assistant_id': self.assistant.sid}, {}):
                self.assertTrue(calls._telnyx_sync_ai_conversation({
                    'id': 'archived-chat', 'metadata': dict(metadata, call_control_id='v3:archived')}))
                self.assertEqual(call.telnyx_ai_assistant, self.assistant)

    def test_unknown_agent_keeps_the_call_assistant(self):
        call = self.env['connect.call'].create({
            'status': 'completed', 'direction': 'incoming', 'telnyx_ai_assistant': self.assistant.id,
            'telnyx_ai_conversation_id': 'unknown-agent'})
        with patch.object(Settings, '_telnyx_api_request', return_value={'data': []}):
            self.assertTrue(call._telnyx_sync_ai_conversation({
                'id': 'unknown-agent', 'metadata': {'assistant_id': 'assistant-removed'}}))
        self.assertEqual(call.telnyx_ai_assistant, self.assistant)

    def test_insight_webhook_resolves_conversation_from_call_control_id(self):
        call = self.env['connect.call'].create({
            'caller': '+15550005555',
            'called': '+15550006666',
            'status': 'completed',
            'direction': 'incoming',
            'telnyx_ai_conversation_id': 'conversation-event',
        })
        self.env['connect.channel'].create({
            'sid': 'v3:event-call',
            'call': call.id,
            'caller': call.caller,
            'called': call.called,
            'status': 'completed',
            'technical_direction': 'inbound',
        })

        def api_response(_settings, _method, path, **kwargs):
            if path == 'ai/conversations/conversation-event':
                return {'data': {
                    'id': 'conversation-event',
                    'metadata': {
                        'assistant_id': self.assistant.sid,
                        'call_control_id': 'v3:event-call',
                    },
                }}
            if path.endswith('/messages'):
                return {'data': [
                    {'role': 'user', 'text': 'Please help me.'},
                ]}
            if path == 'recordings':
                return {'data': []}
            self.fail('Unexpected Telnyx API path: {}'.format(path))

        event = {
            'data': {
                'record_type': 'event',
                'event_type': 'call.conversation_insights.generated',
                'payload': {
                    'call_control_id': 'v3:event-call',
                    'results': [{'result': 'The caller requested help.'}],
                },
            },
        }
        with patch.object(
                Settings, '_telnyx_api_request', autospec=True,
                side_effect=api_response):
            recording = self.env[
                'connect.call'
            ]._telnyx_apply_ai_insights(event)

        self.assertTrue(recording)
        self.assertEqual(recording.call, call)
        self.assertIn('USER: Please help me.', recording.transcript)
        self.assertIn('The caller requested help.', recording.summary)
        self.assertFalse(recording.transcription_pending)

    def test_telnyx_ai_audio_rejects_unconfirmed_recordings(self):
        receipt = self.env['connect.recording'].with_context(skip_transcription=True).create({
            'source': 'telnyx-ai', 'sid': 'ai-audio-retry'})
        item = {'status': 'completed', 'id': 'test-rec', 'call_control_id': 'v3:audio-call',
                'download_urls': {'mp3': 'https://example.test/audio.mp3'}}
        with patch.object(Settings, '_telnyx_api_request') as api, \
                patch.object(type(receipt), '_telnyx_store_audio') as store:
            for reply in ({'errors': ['unconfirmed'], 'data': [item]},
                          {'data': [dict(item, error='unconfirmed')]}, {'data': [dict(item, id=False)]}):
                api.return_value = reply
                receipt._telnyx_attach_ai_audio('v3:audio-call')
                store.assert_not_called()
            api.return_value = {'data': [item]}
            receipt._telnyx_attach_ai_audio('v3:audio-call')
            store.assert_called_once()

    def test_telnyx_ai_audio_is_attached_without_openai_transcription(self):
        self.env['connect.settings'].sudo().set_param(
            'transcript_calls', True)
        owner = self._create_web_phone_user('ai_recording_owner')
        call = self.env['connect.call'].create({
            'caller': '+15550007777',
            'called': '+15550008888',
            'status': 'completed',
            'direction': 'incoming',
            'telnyx_ai_assistant': self.assistant.id,
            'telnyx_ai_fallback_user': owner.id,
            'telnyx_ai_fallback_company': owner.user.company_id.id,
        })
        self.env['connect.channel'].create({
            'sid': 'v3:audio-call',
            'call': call.id,
            'caller': call.caller,
            'called': call.called,
            'status': 'completed',
            'technical_direction': 'inbound',
        })
        conversation = {
            'id': 'conversation-audio',
            'metadata': {
                'assistant_id': self.assistant.sid,
                'call_control_id': 'v3:audio-call',
                'telnyx_conversation_channel': 'phone_call',
            },
        }

        def api_response(_settings, _method, path, **kwargs):
            if path.endswith('/messages'):
                return {'data': [
                    {'role': 'user', 'text': 'Audio test.'},
                    {'role': 'assistant', 'text': 'Understood.'},
                ]}
            if path.endswith('/conversations-insights'):
                return {'data': [{
                    'status': 'completed',
                    'conversation_insights': [
                        {'result': 'Audio test completed.'},
                    ],
                }]}
            if path == 'recordings':
                self.assertEqual(
                    kwargs['params']['filter[call_control_id]'],
                    'v3:audio-call',
                )
                return {'data': [{
                    'id': 'recording-audio',
                    'call_control_id': 'v3:audio-call',
                    'status': 'completed',
                    'duration_millis': 4200,
                    'download_urls': {
                        'mp3': 'https://example.test/audio.mp3',
                    },
                }]}
            self.fail('Unexpected Telnyx API path: {}'.format(path))

        download = MagicMock()
        download.headers = {'Content-Length': '5'}
        download.iter_content.return_value = [b'AUDIO']
        with patch.object(
                Settings, '_telnyx_api_request', autospec=True,
                side_effect=api_response), patch(
                    'odoo.addons.connect_telnyx.models.recording.requests.get',
                    return_value=download,
                ) as get_audio:
            recording = self.env[
                'connect.call'
            ]._telnyx_sync_ai_conversation(conversation)
            self.env['connect.call']._telnyx_sync_ai_conversation(conversation)

        get_audio.assert_called_once_with(
            'https://example.test/audio.mp3', stream=True, timeout=30)
        download.raise_for_status.assert_called_once_with()
        self.assertEqual(recording.telnyx_recording_id, 'recording-audio')
        self.assertEqual(recording.recording_filename, 'recording-audio.mp3')
        self.assertEqual(
            base64.b64decode(recording.recording_attachment), b'AUDIO')
        self.assertEqual(recording.duration, 4)
        self.assertEqual(recording.called_user, owner.user)
        self.assertEqual(recording.call, call)
        self.assertIn('USER: Audio test.', call.transcript)
        self.assertIn('Audio test completed.', call.summary)
        self.assertFalse(recording.media_url)
        self.assertFalse(recording.transcription_pending)
        self.assertFalse(recording.transcription_error)

    def test_telnyx_transcript_queues_summary_without_transcribing_audio(self):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('transcript_calls', False)
        settings.set_param('openai_api_key', 'test-openai-key')
        settings.set_param('delete_recording_after_transcription', True)
        Recording = self.env['connect.recording']
        Recording.search([('transcription_pending', '=', True)]).transcription_pending = False

        conversation = {'id': 'conversation-summary-only'}
        call = self.env['connect.call'].create({
            'telnyx_ai_conversation_id': conversation['id'],
            'status': 'completed',
            'direction': 'incoming',
        })
        supplied_text = 'Could you send me the updated delivery schedule for my order?'

        def api_response(_settings, _method, path, **kwargs):
            if path.endswith('/messages'):
                return {'data': [{'role': 'user', 'text': supplied_text}]}
            if path.endswith('/conversations-insights'):
                raise ValidationError('Insights are unavailable.')
            self.fail(f'Unexpected Telnyx API path: {path}')

        client = MagicMock()
        client.chat.completions.create.return_value.choices[0].message.content = 'Delivery schedule requested.'
        with patch.object(Settings, '_telnyx_api_request', autospec=True, side_effect=api_response), \
                patch.object(CoreSettings, 'get_openai_client', autospec=True, return_value=client), \
                patch.object(self.env.cr, 'commit'):
            recording = call._telnyx_sync_ai_conversation(conversation)
            self.assertFalse(recording.transcription_pending)
            self.assertEqual(recording.transcript, f'USER: {supplied_text}')
            settings.set_param('transcript_calls', True)
            call._telnyx_sync_ai_conversation(conversation)
            self.assertTrue(recording.transcription_pending)
            client.chat.completions.create.assert_not_called()

            Recording._cron_transcribe_recordings()
            self.assertIn('Delivery schedule requested.', call.summary)
            self.assertEqual(recording.transcript, f'USER: {supplied_text}')
            self.assertFalse(recording.transcription_pending)
            self.assertFalse(recording.transcription_price)
            self.assertFalse(recording.transcription_error)
            self.assertEqual(client.chat.completions.create.call_args.kwargs['messages'][-1]['content'],
                             recording.transcript)

            recording.get_transcript()
            call._telnyx_sync_ai_conversation(conversation)
            self.assertFalse(recording.transcription_pending)
            client.chat.completions.create.assert_called_once()
            client.audio.transcriptions.create.assert_not_called()

            call._telnyx_sync_ai_conversation(conversation, summary='Summary supplied by Telnyx.')
            self.assertIn('Summary supplied by Telnyx.', call.summary)

    def test_manual_transcription_does_not_download_audio_for_pending_telnyx_transcript(self):
        recording = self.env['connect.recording'].with_context(skip_transcription=True).create({
            'source': 'telnyx-ai',
            'media_url': 'https://example.test/telnyx-ai.mp3',
        })
        with patch.object(CoreSettings, 'get_openai_client', autospec=True) as get_client:
            self.assertFalse(recording.get_transcript())
        get_client.assert_not_called()


# Company creation must run with every installed accounting extension loaded.
@tagged('post_install', '-at_install')
class TestTelnyxAICompany(TelnyxAssistantCommon):

    def test_ai_call_validates_contact_and_receipt(self):
        partner = self.env['res.partner'].create({
            'name': 'Customer', 'mobile': '+12025550138', 'email': 'private@example.test'})
        caller = self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+15550009999', 'friendly_name': 'Test caller'})
        wizard = self.env['connect.telnyx.ai_call_wizard'].create({
            'assistant': self.assistant.id, 'caller_id': caller.id,
            'partner': partner.id, 'to_number': '+12025550137'})
        office = self.env['res.company'].create({'name': 'Other AI company'})
        with patch.object(Settings, '_telnyx_api_request') as request:
            for number in ('+12025550137', '123x'):
                wizard.to_number = number
                with self.assertRaises(ValidationError):
                    wizard.action_call()
            wizard.to_number = partner.mobile
            partner.company_id = office
            with self.assertRaises(ValidationError):
                wizard.action_call()
            partner.company_id = False
            with patch.object(type(self.assistant), '_messaging_profile') as profile:
                profile.return_value.company_id = office
                with self.assertRaisesRegex(ValidationError, 'calling company'):
                    wizard.action_call()
            request.assert_not_called()
            for receipt in ({}, {'data': None}, {'id': 42}, {'id': 'wrong', 'To': '+12025550137'},
                            {'errors': ['rejected'], 'data': {'CallSid': 'wrong'}}):
                request.return_value = receipt
                fresh = self.env[wizard._name].create({
                    'assistant': self.assistant.id, 'caller_id': caller.id,
                    'partner': partner.id, 'to_number': partner.mobile})
                with self.assertRaisesRegex(ValidationError, 'not confirmed'):
                    fresh.action_call()
            self.assertEqual(request.call_count, 5)
        self.assertFalse(self.env['connect.channel'].search([('sid', '=', 'wrong')]))

    def test_standalone_recordings_keep_their_own_access_rules(self):
        agent = self._create_web_phone_user('ai_standalone_owner')
        recordings = self.env['connect.recording'].sudo().with_context(skip_transcription=True)
        regular, protected = recordings.create([
            {'called_user': agent.user.id, 'source': 'telnyx', 'sid': 'ordinary-audio'},
            {'called_user': agent.user.id, 'source': 'telnyx-ai', 'sid': 'orphaned-ai-audio'},
        ])
        own = self.env['connect.recording'].with_user(agent.user)
        self.assertEqual(own.search([('id', 'in', (regular.id, protected.id))]).ids, [regular.id])
        self.assertFalse(compat.has_access(own.browse(protected.id), 'read'))

    def test_installed_business_tools_respect_company_and_team(self):
        self.assistant.with_context(skip_telnyx_ai_sync=True).write({
            'enable_crm_tools': True, 'enable_helpdesk_tools': True})
        office = self.env['res.company'].create({'name': 'Voice service company'})
        call = self.env['connect.call'].create({
            'caller': '+12025555086', 'status': 'in-progress', 'direction': 'incoming',
            'telnyx_ai_assistant': self.assistant.id, 'routing_company_id': office.id})
        channel = self.env['connect.channel'].create({
            'sid': 'office-business', 'call': call.id, 'caller': call.caller, 'status': 'in-progress'})
        payload = {'title': 'Customer request', 'note': 'Reply in this company'}
        upsert = self.assistant._execute_tool
        lead = upsert('upsert_crm_lead', payload, channel.sid)
        if self.assistant._crm_tool_available():
            self.assertTrue(lead['ok'])
            self.assertEqual(self.env['crm.lead'].browse(lead['lead_id']).company_id, office)
            self.assertEqual(upsert('upsert_crm_lead', payload, channel.sid)['lead_id'], lead['lead_id'])
        else:
            self.assertEqual(lead['error'], 'crm_not_available')
        if not self.assistant._helpdesk_tool_available():
            self.assertEqual(upsert('upsert_helpdesk_ticket', payload, channel.sid)['error'], 'helpdesk_not_available')
            return
        teams = self.env['helpdesk.team']
        local = teams.create({'name': 'Voice support', 'company_id': office.id})
        teams.create({'name': 'Other local team', 'company_id': office.id})
        settings = self.env['connect.settings'].sudo()
        settings.set_param('auto_create_tickets_team', False)
        self.assertEqual(upsert('upsert_helpdesk_ticket', payload, channel.sid)['error'], 'company_team_required')
        settings.set_param('auto_create_tickets_team', local.id)
        result = upsert('upsert_helpdesk_ticket', payload, channel.sid)
        self.assertTrue(result['ok'])
        self.assertEqual(self.env['helpdesk.ticket'].browse(result['ticket_id']).team_id, local)
        self.assertEqual(call.ticket.id, result['ticket_id'])
        self.assertEqual(upsert('upsert_helpdesk_ticket', payload, channel.sid)['ticket_id'], result['ticket_id'])
        other = self.env['helpdesk.ticket'].with_company(office).create({
            'name': 'Another request', 'team_id': local.id, 'partner_phone': call.caller})
        self.assertEqual(other.get_ticket_by_number(call.caller), other)
        before = other.message_ids
        self.assertEqual(upsert('upsert_helpdesk_ticket', payload, channel.sid),
                         {'ok': False, 'error': 'company_record_required'})
        self.assertEqual(call.ticket.id, result['ticket_id'])
        self.assertEqual(other.message_ids, before)

    def test_unscoped_call_keeps_notes_off_a_newer_lead(self):
        self.assistant.with_context(skip_telnyx_ai_sync=True).enable_crm_tools = True
        if not self.assistant._crm_tool_available():
            self.skipTest('Requires connect_crm')
        leads = self.env['crm.lead']
        upsert = self.assistant._execute_tool
        payload = {'title': 'Repair', 'note': 'Private repair details'}
        for linked, phone in ((True, '+12025555089'), (False, '+12025555090')):
            with self.subTest(linked=linked):
                original = leads.create({'name': 'Original request', 'phone': phone}) if linked else leads
                call = self.env['connect.call'].create({
                    'caller': phone, 'status': 'in-progress', 'direction': 'incoming',
                    'telnyx_ai_assistant': self.assistant.id, 'lead': original.id})
                channel = self.env['connect.channel'].create({
                    'sid': 'unscoped-case-%s' % call.id, 'call': call.id, 'caller': phone, 'status': 'in-progress'})
                self.assertFalse(call._telnyx_route_company())
                first = upsert('upsert_crm_lead', payload, channel.sid)
                self.assertTrue(first['ok'])
                self.assertEqual(call.lead, original)
                self.assertEqual(upsert('upsert_crm_lead', payload, channel.sid), first)
                newer = leads.create({'name': 'New request', 'phone': phone})
                self.assertEqual(leads.get_lead_by_number(phone), newer)
                before = newer.message_ids
                self.assertEqual(upsert('upsert_crm_lead', payload, channel.sid),
                                 {'ok': False, 'error': 'company_record_required'})
                self.assertEqual(newer.message_ids, before)
                self.assertEqual(call.lead, original)

    def test_reassigned_number_cannot_redirect_unscoped_voice_tools(self):
        self.assistant.write({'enable_contact_tools': True, 'enable_crm_tools': True, 'enable_helpdesk_tools': True})
        phone = '+12025555088'
        first, second = self.env['res.partner'].create([
            {'name': 'Original customer', 'phone': phone}, {'name': 'New subscriber'}])
        call = self.env['connect.call'].create({
            'called': phone, 'partner': first.id, 'status': 'in-progress', 'direction': 'outgoing',
            'telnyx_ai_assistant': self.assistant.id})
        leg = self.env['connect.channel'].create({
            'sid': 'changed-contact', 'call': call.id, 'called': phone, 'status': 'in-progress'})
        execute = self.assistant._execute_tool
        self.assertEqual(execute('lookup_contact', {}, leg.sid)['partner_id'], first.id)
        first.phone = False
        second.phone = phone
        self.assertEqual(self.assistant._strict_partner_match(phone), (second, 1))
        self.assertFalse(self.assistant._resolve_partner({}, leg.sid))
        self.assertFalse(execute('lookup_contact', {}, leg.sid)['found'])
        payload = {'title': 'Repair', 'note': 'Private details of the original customer'}
        self.assertEqual(execute('add_contact_note', payload, leg.sid), {'ok': False, 'error': 'contact_not_found'})
        for tool in ('upsert_crm_lead', 'upsert_helpdesk_ticket'):
            self.assertEqual(execute(tool, payload, leg.sid), {'ok': False, 'error': 'company_record_required'})
        self.assertFalse(call.telnyx_ai_note_keys)
        self.assertEqual(call.partner, first)

    def test_shared_phone_does_not_redirect_ticket_notes(self):
        self.assistant.with_context(skip_telnyx_ai_sync=True).enable_helpdesk_tools = True
        if not self.assistant._helpdesk_tool_available():
            self.skipTest('Requires connect_helpdesk')
        phone = '+12025555087'
        customer, other = self.env['res.partner'].create([
            {'name': name, 'phone': phone} for name in ('Customer A', 'Customer B')])
        team = self.env['helpdesk.team'].create({'name': 'Shared line', 'company_id': self.env.company.id})
        ticket = self.env['helpdesk.ticket'].create({
            'name': 'Other case', 'partner_id': other.id, 'partner_phone': phone, 'team_id': team.id})
        call = self.env['connect.call'].create({
            'called': phone, 'partner': customer.id, 'status': 'in-progress', 'direction': 'outgoing',
            'telnyx_ai_assistant': self.assistant.id, 'routing_company_id': self.env.company.id})
        channel = self.env['connect.channel'].create({
            'sid': 'shared-line', 'call': call.id, 'called': phone, 'status': 'in-progress'})
        self.assertEqual(ticket.get_ticket_by_number(phone), ticket)
        payload = {'title': 'Repair', 'note': 'Private repair details'}
        result = self.assistant._execute_tool('upsert_helpdesk_ticket', payload, channel.sid)
        self.assertEqual(result, {'ok': False, 'error': 'company_record_required'})
        self.assertFalse(ticket.message_ids.filtered(lambda m: payload['note'] in (m.body or '')))
        self.assertFalse(call.telnyx_ai_note_keys)

    def test_company_scoped_tools_and_transfer_targets(self):
        office = self.env['res.company'].create({'name': 'Customer service branch'})
        partner = self.env['res.partner'].create({
            'name': 'Private customer', 'phone': '+12025555085', 'company_id': self.env.company.id})
        local = partner.copy({'name': 'Right branch', 'company_id': office.id})
        call = self.env['connect.call'].create({
            'caller': local.phone, 'status': 'in-progress', 'direction': 'incoming',
            'routing_company_id': office.id})
        channel = self.env['connect.channel'].create({
            'sid': 'office-tools', 'call': call.id, 'caller': local.phone, 'status': 'in-progress'})
        someone = self._create_web_phone_user('agents_elsewhere')
        manager = self._create_web_phone_user('branch_manager')
        manager.user.write({'company_ids': [(4, office.id)]})
        group = self.env['connect.telnyx.callflow'].create({
            'name': 'Support', 'ring_users': [(6, 0, (manager | someone).ids)]})
        self.assistant.with_context(skip_telnyx_ai_sync=True).write({
            'receptionist_mode': 'company', 'transfer_callflows': [(6, 0, group.ids)],
            'check_registration_before_transfer': False})
        self.assertIn('AIAssistant', self.assistant._render({'CallSid': channel.sid}))
        self.assertEqual(call.telnyx_ai_assistant, self.assistant)
        targets, unavailable = self.assistant._transfer_targets(call)
        self.assertFalse(unavailable)
        self.assertEqual(len(targets), 1)
        self.assertIn(manager.telnyx_client_username, targets[0]['to'])
        self.assertNotIn(someone.name, targets[0]['name'])
        lookup = self.assistant._execute_tool('lookup_contact', {}, channel.sid)
        self.assertEqual(lookup['partner_id'], local.id)
        self.assertEqual(lookup['match_count'], 1)
        self.assertTrue(self.assistant._execute_tool(
            'add_contact_note', {'note': 'Company-specific callback'}, channel.sid)['ok'])
        self.assertTrue(local.message_ids.filtered(lambda m: 'Company-specific callback' in (m.body or '')))
        self.assertFalse(partner.message_ids.filtered(lambda m: 'Company-specific callback' in (m.body or '')))
        local.company_id = False
        shared = self.assistant._execute_tool('add_contact_note', {'note': 'Shared'}, channel.sid)
        self.assertFalse(shared['ok'])
        local.active = False
        self.assertFalse(self.assistant._execute_tool('lookup_contact', {}, channel.sid)['found'])
        wrong = self.Assistant.create({'name': 'Another agent', 'sid': 'other-agent'})
        self.assertFalse(wrong._execute_tool('lookup_contact', {}, channel.sid)['ok'])


@tagged('post_install', '-at_install')
class TestTelnyxAcceptance(TelnyxAssistantCommon):

    def setUp(self):
        super().setUp()
        self.employee = self._create_web_phone_user('acceptance_manager')
        self.assistant.write({
            'manager': self.employee.id, 'transfer_enabled': True,
            'check_registration_before_transfer': False,
            'transfer_tool_sid': 'tool-acceptance', 'version_id': 'v-acceptance',
        })

    def deployed(self):
        tool = dict(self.assistant._transfer_tool_payload(), shared=True)
        return {'id': self.assistant.sid, 'version_id': self.assistant.version_id,
                'tools': [tool]}

    def test_disable_and_reenable_detaches_and_reuses_library_tool(self):
        self.assistant.transfer_enabled = False
        with patch.object(Settings, '_telnyx_api_request', return_value={'version_id': 'detached'}) as request:
            self.assistant.action_push_to_telnyx()
            request.assert_called_once()
            self.assertEqual(request.call_args.args, ('POST', 'ai/assistants/assistant-test'))
            self.assertEqual(request.call_args.kwargs['payload']['tool_ids'], [])
            self.assertEqual(self.assistant._transfer_targets(), ([], []))
            self.assertEqual(self.assistant.version_id, 'detached')
            self.assertEqual(self.assistant.transfer_tool_sid, 'tool-acceptance')

            request.reset_mock()
            self.assistant.transfer_enabled = True
            self.assistant.action_push_to_telnyx()
            self.assertEqual([item.args for item in request.call_args_list], [
                ('PATCH', 'ai/tools/tool-acceptance'), ('POST', 'ai/assistants/assistant-test')])
            self.assertEqual(request.call_args.kwargs['payload']['tool_ids'], ['tool-acceptance'])

    def test_missing_destination_does_not_republish_a_detached_transfer_tool(self):
        self.assistant.manager = False
        with patch.object(Settings, '_telnyx_api_request', side_effect=ValidationError('offline')) as request:
            with self.assertRaises(ValidationError):
                self.assistant.action_push_to_telnyx()
            request.assert_called_once()
            self.assertEqual(request.call_args.args, ('POST', 'ai/assistants/assistant-test'))
            self.assertEqual(request.call_args.kwargs['payload']['tool_ids'], [])
        self.assertEqual(self.assistant.transfer_tool_sid, 'tool-acceptance')
        self.assertEqual(self.assistant.version_id, 'v-acceptance')

    def test_auto_sync_rejects_batch_before_first_remote_delete(self):
        other = self.Assistant.create({'name': 'Another agent', 'instructions': 'Help.', 'sid': 'assistant-other'})
        self.env['connect.settings'].sudo().set_param('telnyx_auto_sync', True)
        agents = (self.assistant | other).with_context(skip_telnyx_ai_sync=False)
        with patch.object(Settings, '_telnyx_api_request', side_effect=[{}, {'errors': ['busy']}]) as request:
            with self.assertRaisesRegex(UserError, 'one at a time'):
                agents.unlink()
            request.assert_not_called()
        self.assertEqual(agents.exists(), agents)

    def test_auto_sync_keeps_assistant_when_delete_is_refused(self):
        self.env['connect.settings'].sudo().set_param('telnyx_auto_sync', True)
        for result in ({'errors': ['refused']}, {'data': {'errors': ['refused']}}):
            with patch.object(Settings, '_telnyx_api_request', return_value=result) as request:
                with self.assertRaisesRegex(ValidationError, 'did not confirm assistant deletion'):
                    self.assistant.with_context(skip_telnyx_ai_sync=False).unlink()
                request.assert_called_once_with('DELETE', 'ai/assistants/assistant-test')
            self.assertTrue(self.assistant.exists())

    def test_auto_sync_unlink_accepts_an_assistant_missing_in_telnyx(self):
        self.env['connect.settings'].sudo().set_param('telnyx_auto_sync', True)
        assistant = self.assistant.with_context(skip_telnyx_ai_sync=False)
        with patch.object(Settings, '_telnyx_api_request',
                          side_effect=ValidationError('Telnyx API returned HTTP 500')):
            with self.assertRaises(ValidationError):
                assistant.unlink()
        self.assertTrue(assistant.exists())
        with patch.object(Settings, '_telnyx_api_request',
                          side_effect=ValidationError('Telnyx API returned HTTP 404: Not found')):
            assistant.unlink()
        self.assertFalse(assistant.exists())

    def test_auto_sync_unlink_preserves_tool_of_restorable_assistant(self):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('telnyx_auto_sync', True)
        with patch.object(Settings, '_telnyx_api_request', return_value={}) as request:
            self.assistant.with_context(skip_telnyx_ai_sync=False).unlink()
            request.assert_called_once_with('DELETE', 'ai/assistants/assistant-test')
        self.assertFalse(self.assistant.exists())

    def test_strict_tool_and_normal_rollback(self):
        self.assistant.write({'require_transfer_acceptance': True,
                              'transfer_acceptance_timeout': 45})
        params = self.assistant._transfer_tool_payload()['transfer']
        self.assertEqual(params['warm_transfer_acceptance'], {
            'enabled': True, 'require_acceptance': True, 'timeout_secs': 45,
            'end_user_target_context_mode': 'private',
        })
        self.assertIn('explicit yes', params['warm_transfer_instructions'])
        self.assertIn('return to the caller', self.assistant._effective_instructions())
        self.assertEqual(params['voicemail_detection']['on_voicemail_detected']['action'],
                         'stop_transfer')
        self.assistant.require_transfer_acceptance = False
        with patch.object(Settings, '_telnyx_api_request', autospec=True) as request:
            self.assistant._sync_transfer_tool()
            self.assertEqual(request.call_args.args[1:3], ('PATCH', 'ai/tools/tool-acceptance'))
            rollback = request.call_args.kwargs['payload']['transfer']['warm_transfer_acceptance']
            self.assertFalse(rollback['enabled'])
            self.assertFalse(rollback['require_acceptance'])
            self.assertTrue(self.assistant._transfer_targets()[0])
            self.assertEqual(request.call_count, 1)

    def test_only_verified_tool_releases_destination(self):
        self.assistant.require_transfer_acceptance = True
        with patch.object(Settings, '_telnyx_api_request', autospec=True,
                          side_effect=[{'data': self.deployed()}, None]) as request:
            targets, _missing = self.assistant._transfer_targets()
            self.assertEqual(len(targets), 1)
            self.assertIn('client-acceptance_manager', targets[0]['to'])
            self.assertEqual([c.args[1] for c in request.call_args_list], ['GET', 'GET'])
            self.assertTrue(request.call_args.kwargs['allow_missing'])

    def test_drift_or_provider_failure_hides_targets(self):
        self.assistant.require_transfer_acceptance = True
        for changes in ({'enabled': False}, {'require_acceptance': False},
                        {'end_user_target_context_mode': 'shared'}, {'timeout_secs': 90}):
            remote = self.deployed()
            remote['tools'][0]['transfer']['warm_transfer_acceptance'].update(changes)
            with self.subTest(changes=changes), patch.object(
                    Settings, '_telnyx_api_request', return_value=remote):
                self.assertEqual(self.assistant._transfer_targets(), ([], []))
        for responses in ([ValidationError('unreachable')], [self.deployed(), {'rules': []}],
                          [dict(self.deployed(), version_id='other')], [{}],
                          [dict(self.deployed(), tools=self.deployed()['tools'] * 2)]):
            with patch.object(Settings, '_telnyx_api_request', side_effect=responses):
                self.assertEqual(self.assistant._transfer_targets(), ([], []))

    def test_timeout_limits(self):
        for timeout in (0, 9, 601):
            with self.assertRaises(ValidationError):
                self.assistant.transfer_acceptance_timeout = timeout
        for timeout in (10, 600):
            self.assistant.transfer_acceptance_timeout = timeout

    def test_check_published_acceptance_and_live_routing_use_same_gets(self):
        self.assistant.require_transfer_acceptance = True
        with patch.object(type(self.env['connect.settings']), '_telnyx_check_binding'), patch.object(
                Settings, '_telnyx_api_request', side_effect=[self.deployed(), None] * 2) as request:
            result = self.assistant.action_check_transfer_acceptance()
            self.assertEqual(result['params']['type'], 'success')
            notice = result['params']['message']
            for check in ('No call', 'two-way audio', 'caller hears', 'refusal', 'timeout'):
                self.assertIn(check, notice)
            self.assertTrue(self.assistant._strict_transfer_ready())
            self.assertEqual(request.call_args_list[:2], request.call_args_list[2:])
            self.assertEqual([x.args[0] for x in request.call_args_list], ['GET'] * 4)
            self.assertEqual(request.call_args_list[0].kwargs['params'],
                             {'fetch_dynamic_variables_from_webhook': 'false'})

    def test_reserved_transfer_name_conflict_withholds_sip_targets(self):
        self.assistant.require_transfer_acceptance = True
        for kind in ('webhook', 'function', 'client_side_tool'):
            remote = self.deployed()
            remote['tools'].append({'type': kind, kind: {'name': 'complete_transfer', 'url': 'PRIVATE'}})
            with patch.object(type(self.env['connect.settings']), '_telnyx_check_binding'), patch.object(
                    Settings, '_telnyx_api_request', return_value=remote):
                result = self.assistant.action_check_transfer_acceptance()
                self.assertEqual(result['params']['type'], 'warning')
                self.assertIn('complete_transfer', result['params']['message'])
                self.assertNotIn('PRIVATE', str(result))
                self.assertEqual(self.assistant._transfer_targets(), ([], []))

    def test_changed_briefing_caller_and_voicemail_are_blocked(self):
        self.assistant.require_transfer_acceptance = True
        for changes in ({'from': 'another'}, {'warm_transfer_instructions': ''},
                        {'warm_message_delay_ms': 100}, {'voicemail_detection': None},
                        {'voicemail_detection': {'detection_mode': 'premium',
                                                 'on_voicemail_detected': {'action': 'bridge'}}}):
            remote = self.deployed()
            remote['tools'][0]['transfer'].update(changes)
            with patch.object(Settings, '_telnyx_api_request', return_value=remote):
                self.assertEqual(self.assistant._transfer_targets(), ([], []))
        with patch.object(type(self.env['connect.settings']), '_telnyx_check_binding'), patch.object(
                Settings, '_telnyx_api_request', side_effect=ValidationError('PRIVATE')):
            result = self.assistant.action_check_transfer_acceptance()
            self.assertNotIn('PRIVATE', str(result))
            self.assertEqual(result['params']['type'], 'warning')

    def test_assistant_configuration_is_private_even_for_supervisors(self):
        private = {
            'sid', 'version_id', 'description', 'instructions', 'greeting', 'voice', 'model',
            'manager', 'transfer_callflows', 'transfer_tool_sid', 'warm_transfer_instructions',
            'keypad_acceptance', 'record_calls', 'recording_redaction', 'enable_contact_tools',
            'enable_crm_tools', 'enable_helpdesk_tools', 'tool_token',
        }
        for role in ('connect.group_user', 'connect.group_reporting'):
            self._grant_group(self.employee.user, role)
            reader = self.assistant.with_user(self.employee.user)
            self.assertEqual(reader.read(['name'])[0]['name'], self.assistant.name)
            self.assertFalse(private.intersection(reader.fields_get(attributes=['type'])))
            for name in ('instructions', 'warm_transfer_instructions', 'keypad_acceptance'):
                with self.subTest(role=role, name=name), self.assertRaises(AccessError):
                    reader.read([name])
        self._grant_group(self.employee.user, 'connect.group_admin')
        manager = self.assistant.with_user(self.employee.user)
        self.assertTrue(private.issubset(manager.fields_get(attributes=['type'])))
        self.assertEqual(manager.instructions, self.assistant.instructions)
        routing = self.assistant.with_user(self.env.ref('connect.user_connect_webhook'))
        self.assertEqual(routing.sid, self.assistant.sid)
        with self.assertRaises(AccessError):
            routing.read(['tool_token'])

    def test_reader_can_select_assistant_but_cannot_manage_or_dispatch(self):
        reader = self.assistant.with_user(self.employee.user)
        self.assertEqual(reader.read(['name'])[0]['name'], self.assistant.name)
        with patch.object(Settings, '_telnyx_api_request') as request:
            for action in (reader.action_push_to_telnyx, reader.action_rotate_tool_token, reader.sync,
                           reader.action_check_transfer_acceptance, reader.action_call_with_assistant,
                           reader.create_extension, reader.env['connect.call'].telnyx_sync_ai_conversations_batch):
                with self.subTest(action=action.__name__), self.assertRaises(AccessError):
                    action()
            request.assert_not_called()

    def test_duplicate_does_not_share_the_extension(self):
        exten = self.env['connect.telnyx.exten'].create({
            'number': '7391', 'dst': '%s,%s' % (self.assistant._name, self.assistant.id)})
        self.assertEqual(self.assistant.exten, exten)
        duplicate = self.assistant.copy()
        self.assertFalse(duplicate.exten)
        self.assertFalse(duplicate.exten_number)
        self.assertEqual(exten.dst, self.assistant)
