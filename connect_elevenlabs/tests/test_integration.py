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
        tool = self.env.ref('connect_elevenlabs.agent_tool_transfer_to_exten').with_user(reader)
        self.assertFalse(hasattr(tool, 'compute_agent_tools_config'))
        with self.assertRaises(AccessError):
            tool.remove_all_from_elevenlabs()
        with self.assertRaises(AccessError):
            self.settings.with_user(reader).get_elevenlabs_client()
        with self.assertRaises(AccessError):
            self.agents.with_user(reader).build_initiation_payload()
        with self.assertRaises(AccessError):
            self.agents.with_user(reader).transfer('CAexample', '123')
        with self.assertRaises(AccessError):
            self.calls.with_user(reader).create_from_elevenlabs_inbound({})

    def test_token_only_on_internal_tools(self):
        internal = self.env.ref('connect_elevenlabs.agent_tool_transfer_to_exten')
        with self.assertNoLogs('odoo.addons.connect_elevenlabs.models.agent_tool', level='INFO'):
            schema = internal._compute_agent_tools_config()['api_schema']
        self.assertEqual(schema['request_headers']['x-elevenlabs-agent-token'], 'test-token')
        self.assertEqual(schema['request_body_schema']['properties']['channel_sid']['dynamic_variable'],
                         'sip_connect_channel_sid')
        tool = self.tools.new({'name': 'external', 'url': 'https://other.example/test',
                               'tool_type': 'webhook'})
        self.assertFalse(tool._compute_agent_tools_config()['api_schema']['request_headers'])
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
        sync.assert_called_once()
        schema = tools[0]._compute_agent_tools_config()['api_schema']
        self.assertEqual(schema['request_body_schema']['properties']['count']['constant_value'], 42)

    def test_failed_initiation_update_rolls_back_token(self):
        self.settings.set_param('elevenlabs_enabled', True)
        settings = self.settings.search([], limit=1)
        with patch.object(type(settings), 'get_elevenlabs_client') as client:
            client.return_value.conversational_ai.settings.update.side_effect = RuntimeError('offline')
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                settings.elevenlabs_reset_token()
        self.assertEqual(settings.elevenlabs_agent_token, 'test-token')

    def test_agent_routing_and_publication(self):
        voice = self.env['connect.elevenlabs_voice'].create({'name': 'Test', 'voice_id': 'test-route'})
        with patch.object(type(self.env['oduist.license']), 'check_license', return_value=True):
            agent = self.agents.with_context(skip_elevenlabs=True).create({
                'name': 'Reception', 'voice': voice.id, 'prompt': 'Hello',
                'agent_uid': 'agent_test', 'el_virtual_number_uid': 'virtual_test',
                'additional_languages': [Command.set([self.env['res.lang'].search([], limit=1).id])],
                'model': 'eleven_turbo_v2_5', 'turn_timeout': 5, 'silence_end_call_timeout': 20,
            })
            duplicate = agent.copy()
            self.assertFalse(duplicate.el_virtual_number_uid)
            self.assertFalse(duplicate.agent_uid)
            call = self.calls.create({'caller': '+15552220000', 'called': '+15559990000'})
            leg = self.env['connect.channel'].create({'sid': 'CAparent', 'call': call.id})
            xml = str(agent.render({'CallSid': leg.sid, 'Caller': call.caller, 'Called': call.called}))
            self.assertIn('sip:agent_test@', xml)
            self.assertIn('X-Connect-Channel-Sid=CAparent', xml)
            dyn = agent.build_initiation_payload(call_ref=call.id, call_sid='CAchild')['dynamic_variables']
            self.assertEqual(dyn['sip_connect_channel_sid'], leg.sid)
            self.assertEqual(dyn['sip_connect_call_ref'], str(call.id))
            with patch('odoo.addons.connect_elevenlabs.models.agent.ConversationalConfig',
                       side_effect=lambda **kw: kw):
                config = agent._build_conversational_config()
            self.assertEqual(config['tts']['model_id'], agent.model)
            self.assertEqual(config['turn'], {'turn_timeout': 5, 'silence_end_call_timeout': 20})
            exten = self.env['connect.twilio.exten'].create({'number': '7983'})
            with patch.object(type(self.settings), 'get_client') as client:
                agent.transfer(leg.sid, exten.number)
                client.assert_not_called()
                exten.is_published = True
                self.assertEqual(agent.transfer(leg.sid, exten.number), 'Transfer Successful')
                client.return_value.calls.assert_called_once_with(leg.sid)

    def test_transcription_uses_storage_and_respects_the_switch(self):
        self.settings.set_param('transcript_provider', 'elevenlabs')
        self.settings.set_param('elevenlabs_enabled', True)
        recording = self.env['connect.recording'].sudo().with_context(skip_transcription=True).create({
            'recording_attachment': BinaryBytes(b'audio')})
        with patch.object(type(self.env['oduist.license']), 'check_license', return_value=True), \
                patch.object(type(self.settings), 'get_elevenlabs_client') as client:
            convert = client.return_value.speech_to_text.convert

            def transcribe(file, **kwargs):
                self.assertEqual(file.read(), b'audio')
                return type('Result', (), {'text': 'A short call'})()

            convert.side_effect = transcribe
            recording.transcribe_recording('test', 'summary')
            self.assertEqual(recording.transcript, 'A short call')
            with self.assertLogs('odoo.addons.connect_elevenlabs.models.recording', level='ERROR'), \
                    patch.object(type(recording), '_fetch_media_to', side_effect=ValueError('missing media')):
                recording.transcribe_recording('test', 'summary')
            self.assertEqual(recording.transcription_error, 'missing media')
            self.settings.set_param('elevenlabs_enabled', False)
            with patch('odoo.addons.connect.models.recording.Recording.transcribe_recording') as core:
                recording.transcribe_recording('test', 'summary')
                core.assert_called_once()
            convert.assert_called_once()
