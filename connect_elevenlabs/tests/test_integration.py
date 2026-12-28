import logging
from unittest.mock import patch

from odoo import Command
from odoo.tools.binary import BinaryBytes
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestIntegration(TransactionCase):
    def setUp(self):
        super().setUp()
        self.settings = self.env['connect.settings'].sudo()
        self.agents = self.env['connect.elevenlabs_agent'].sudo()
        self.tools = self.env['connect.elevenlabs_agent_tool'].sudo()
        self.calls = self.env['connect.call'].sudo()
        self.settings.set_param('elevenlabs_agent_token', 'test-token')

    def test_read_only_user_cannot_invoke_privileged_methods(self):
        reader = new_test_user(self.env, login='el_reader', groups='connect.group_user')
        tool = self.env.ref('connect_elevenlabs.agent_tool_create_partner').with_user(reader)
        self.assertFalse(hasattr(tool, 'compute_agent_tools_config'))
        with self.assertRaises(AccessError):
            tool.remove_all_from_elevenlabs()
        with self.assertRaises(AccessError):
            self.settings.with_user(reader).get_elevenlabs_client()
        with self.assertRaises(AccessError):
            self.agents.with_user(reader).build_initiation_payload()
        with self.assertRaises(AccessError):
            self.calls.with_user(reader).create_from_elevenlabs_inbound({})

    def test_token_only_on_internal_tools(self):
        internal = self.env.ref('connect_elevenlabs.agent_tool_create_partner')
        # Odoo 16 on Python 3.9 has an unreliable assertNoLogs.
        with patch.object(logging.Logger, 'handle', autospec=True) as handle:
            schema = internal._compute_agent_tools_config()['api_schema']
        self.assertFalse([entry for entry in handle.call_args_list if 'test-token' in entry.args[1].getMessage()
                          or entry.args[1].name.startswith('odoo.addons.connect_elevenlabs')])
        self.assertEqual(schema['request_headers']['x-elevenlabs-agent-token'], 'test-token')
        self.assertEqual(schema['request_body_schema']['properties']['call_id']['dynamic_variable'],
                         'sip_connect_call_ref')
        tool = self.tools.new({'name': 'external', 'url': 'https://other.example/test',
                               'tool_type': 'webhook'})
        self.assertFalse(tool._compute_agent_tools_config()['api_schema']['request_headers'])
        for url in ('https://user@other.example', 'https://other.example?access_token=hidden',
                    'https://other.example#private', 'https://other.example:bad/'):
            tool.url = url
            with self.assertRaises(ValidationError):
                tool.get_tool_url()
        tool.url = False
        for path in ('//other.example/test', 'https://other.example/test'):
            tool.path = path
            with self.assertRaises(ValidationError):
                tool.get_tool_url()

    def test_batch_tools_and_typed_constants(self):
        with patch.object(type(self.tools), '_sync_to_elevenlabs') as sync:
            tools = self.tools.with_context(install_mode=False).create([
                {'name': 'batch_webhook', 'description': 'Webhook', 'path': '/test',
                 'params': [Command.create({
                     'name': 'count', 'value_type': 'constant_value',
                     'data_type': 'integer', 'constant_value': '42',
                 })]},
                {'name': 'batch_system', 'description': 'System', 'tool_type': 'system'},
            ])
        sync.assert_not_called()
        schema = tools[0]._compute_agent_tools_config()['api_schema']
        self.assertEqual(schema['request_body_schema']['properties']['count']['constant_value'], 42)

    def test_token_rotation_is_local_and_reversible_during_grace(self):
        settings = self.settings.search([], limit=1)
        with patch.object(type(settings), '_elevenlabs_api') as client:
            settings.elevenlabs_reset_token()
            self.assertNotEqual(settings.elevenlabs_agent_token, 'test-token')
            self.assertEqual(settings.elevenlabs_previous_token, 'test-token')
            with self.assertRaises(ValidationError):
                settings.elevenlabs_reset_token()
            settings.elevenlabs_finish_rotation()
            self.assertFalse(settings.elevenlabs_previous_token)
            client.assert_not_called()

    def test_transcription_uses_storage_and_respects_the_switch(self):
        self.settings.set_param('transcript_provider', 'elevenlabs')
        self.settings.set_param('elevenlabs_enabled', True)
        recording = self.env['connect.recording'].sudo().with_context(skip_transcription=True).create({
            'recording_attachment': BinaryBytes(b'audio')})
        with patch.object(type(self.settings), 'get_elevenlabs_client') as client:
            convert = client.return_value.speech_to_text.convert

            def transcribe(file, **kwargs):
                self.assertEqual(file.read(), b'audio')
                return type('Result', (), {'text': 'A short call'})()

            convert.side_effect = transcribe
            recording.transcribe_recording('test', 'summary')
            self.assertEqual(recording.transcript, 'A short call')
            recording.transcribe_recording('test', 'summary')
            self.assertFalse(recording.transcription_error)
            self.assertEqual(recording.elevenlabs_stt_state, 'done')
            self.settings.set_param('elevenlabs_enabled', False)
            with patch('odoo.addons.connect.models.recording.Recording.transcribe_recording') as core:
                recording.transcribe_recording('test', 'summary')
                core.assert_called_once()
            convert.assert_called_once()
