# -*- coding: utf-8 -*-
import json
from unittest import mock

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.tests.common import HttpCase, TransactionCase


@tagged('post_install', '-at_install', 'connect_pipecat')
class TestPipecatAgent(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('pipecat_sidecar_url', 'wss://voice.example.com')
        cls.agent = cls.env['connect.pipecat.agent'].create({
            'name': 'Reception',
            'system_prompt': 'Help the caller.',
            'record_calls': False,
        })

    def test_generate_dialplan(self):
        exten = self.env['connect.freeswitch.exten'].create({
            'number': '9100',
            'model': 'connect.pipecat.agent',
            'res_id': self.agent.id,
        })
        xml = self.agent.generate_dialplan({}, exten=exten)
        self.assertIn('uuid_audio_fork(', xml)
        self.assertIn('wss://voice.example.com/ws?call_uuid=', xml)
        self.assertIn('agent_id=%s' % self.agent.id, xml)
        self.assertIn('MOD_AUDIO_BASIC_AUTH_USERNAME=pipecat', xml)
        self.assertIn('MOD_AUDIO_BASIC_AUTH_PASSWORD=', xml)
        self.assertIn('application="park"', xml)
        self.assertIn('park_timeout=%s' % self.agent.max_duration, xml)
        self.assertTrue(self.agent.generate_dialplan._api_private)
        self.assertIn('mono 16k pipecat {} true true 16000', xml)

    def test_parked_channel_sends_frames(self):
        # mod_audio_fork plays the agent's audio by replacing sent frames.
        template = self.env.ref('connect_pipecat.fs_template_dialplan_pipecat_agent')
        for dialplan in (self.agent.generate_dialplan({}), template.default_content):
            self.assertLess(dialplan.index('data="send_silence_when_idle=-1"'),
                            dialplan.index('application="park"'))

    def test_dialplan_matches_number_dialed_through_pattern(self):
        exten = self.env['connect.freeswitch.exten'].create({
            'number': '98[45]9', 'model': self.agent._name, 'res_id': self.agent.id,
        })
        xml = self.agent.generate_dialplan(
            {'Caller-Destination-Number': '9849'}, exten=exten)
        self.assertIn('expression="^9849$"', xml)

    def test_shared_keys_keep_the_provider_restriction(self):
        for name in ('deepgram_api_key', 'elevenlabs_api_key'):
            self.assertEqual(self.settings._fields[name].groups, 'base.group_erp_manager')

    def test_service_token_is_stored_without_spaces(self):
        settings = self.settings.search([], limit=1)
        settings.write({'display_pipecat_service_token': ' %s\n' % ('t' * 24)})
        self.assertEqual(settings.pipecat_service_token, 't' * 24)
        settings.write({'display_pipecat_service_token': '*' * 24})
        self.assertEqual(settings.pipecat_service_token, 't' * 24)

    def test_service_token_fits_the_basic_auth_header(self):
        settings = self.settings.search([], limit=1)
        settings.write({'display_pipecat_service_token': 'a' * 82})
        self.assertEqual(settings.pipecat_service_token, 'a' * 82)
        with self.assertRaises(ValidationError):
            settings.write({'display_pipecat_service_token': 'b' * 83})

    def test_sidecar_url_helpers_are_not_callable_over_rpc(self):
        # They read the admin-only settings with sudo().
        for name in ('get_pipecat_ws_url', 'get_pipecat_http_url'):
            self.assertTrue(getattr(self.settings, name)._api_private)

    def test_malformed_sidecar_url_reports_down(self):
        settings = self.settings.search([], limit=1)
        settings.pipecat_sidecar_url = 'ws://voice.example.com:port'
        self.assertFalse(settings.check_pipecat_status())
        self.assertEqual(settings.pipecat_status, 'DOWN')

    def test_health_failure_persists_status(self):
        settings = self.settings.search([], limit=1)
        settings.pipecat_status = 'UP'
        with mock.patch('httpx.get', side_effect=ValueError('bad response')):
            self.assertFalse(settings.check_pipecat_status())
        self.assertEqual(settings.pipecat_status, 'DOWN')

    def test_create_extension_action(self):
        action = self.agent.create_extension()
        self.assertEqual(action['res_model'], 'connect.freeswitch.exten')
        self.assertEqual(
            action['context']['default_dst'],
            'connect.pipecat.agent,%s' % self.agent.id,
        )

    def test_exten_destination_selection(self):
        selection = dict(
            self.env['connect.freeswitch.exten']._fields['dst'].selection,
        )
        self.assertEqual(selection['connect.pipecat.agent'], 'AI Agent')

    def test_connect_user_is_read_only(self):
        user = new_test_user(
            self.env, login='pipecat-read-only',
            groups='base.group_user,connect.group_user',
        )
        record = self.agent.with_user(user)
        self.assertEqual(record.name, 'Reception')
        with self.assertRaises(AccessError):
            record.write({'name': 'Changed'})


@tagged('post_install', '-at_install', 'connect_pipecat')
class TestPipecatAPI(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.token = cls.settings.get_param('pipecat_service_token')
        cls.settings.set_param('openai_api_key', 'openai-test-key')
        cls.agent = cls.env['connect.pipecat.agent'].create({
            'name': 'API Agent',
            'system_prompt': 'Be concise.',
            'stt_provider': 'openai',
            'llm_provider': 'openai',
            'tts_provider': 'openai',
        })
        cls.transfer_exten = cls.env['connect.freeswitch.exten'].create({
            'number': '9200',
        })
        cls.agent.transfer_exten = cls.transfer_exten
        cls.call = cls.env['connect.call'].create({
            'caller': '+15550000001',
            'called': '9100',
            'status': 'completed',
            'direction': 'incoming',
        })
        cls.channel = cls.env['connect.channel'].create({
            'sid': 'pipecat-call-uuid',
            'call': cls.call.id,
            'caller': '+15550000001',
            'called': '9100',
            'status': 'completed',
            'technical_direction': 'inbound',
        })
        cls.recording = cls.env['connect.recording'].with_context(
            skip_transcription=True,
        ).create({
            'call': cls.call.id,
            'channel': cls.channel.id,
            'call_sid': cls.channel.sid,
            'sid': cls.channel.sid + '__pipecat',
            'status': 'completed',
            'source': 'freeswitch',
        })

    def _headers(self, token=None):
        return {
            'Authorization': 'Bearer %s' % (token or self.token),
            'Content-Type': 'application/json',
        }

    def _post(self, path, payload, token=None):
        return self.opener.post(
            self.base_url() + path,
            data=json.dumps(payload), headers=self._headers(token),
        )

    def test_agent_rejects_missing_and_wrong_bearer(self):
        response = self.url_open('/pipecat/agent/%s' % self.agent.id)
        self.assertEqual(response.status_code, 401)
        response = self.url_open(
            '/pipecat/agent/%s' % self.agent.id,
            headers=self._headers('wrong-token'),
        )
        self.assertEqual(response.status_code, 401)

    def test_agent_config_returns_selected_provider_key(self):
        response = self.url_open(
            '/pipecat/agent/%s' % self.agent.id,
            headers=self._headers(),
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['llm']['provider'], 'openai')
        self.assertEqual(data['llm']['api_key'], 'openai-test-key')
        self.assertNotIn('anthropic_api_key', response.text)

    def test_agent_config_strips_a_pasted_key(self):
        self.settings.set_param('openai_api_key', ' openai-test-key ')
        data = self.url_open(
            '/pipecat/agent/%s' % self.agent.id, headers=self._headers(),
        ).json()
        self.assertEqual(data['llm']['api_key'], 'openai-test-key')

    def test_call_result_updates_call_and_recording(self):
        response = self._post('/pipecat/call-result', {
            'call_uuid': self.channel.sid,
            'transcript': 'Caller: Hello\nAgent: Hi',
            'summary': 'The caller said hello.',
        })
        self.assertEqual(response.status_code, 200)
        self.recording.invalidate_recordset()
        self.call.invalidate_recordset()
        self.assertEqual(self.recording.transcript, 'Caller: Hello\nAgent: Hi')
        self.assertIn('The caller said hello.', str(self.recording.summary))
        self.assertIn('The caller said hello.', str(self.call.summary))
        self.assertFalse(self.recording.transcription_pending)

    def test_transfer_stops_fork_then_transfers(self):
        calls = []
        recording_url = self.settings.get_recording_webhook_url()
        self.assertTrue(recording_url)

        def fake_api(_settings, command, args=''):
            calls.append((command, args))
            return '+OK'

        with mock.patch.object(
                type(self.env['connect.settings']), 'freeswitch_api', fake_api):
            response = self._post('/pipecat/transfer', {
                'call_uuid': self.channel.sid,
                'agent_id': self.agent.id,
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(calls, [
            ('uuid_audio_fork', '%s stop pipecat' % self.channel.sid),
            ('bgapi', 'uuid_record %s stop %s/%s__pipecat.wav' % (
                self.channel.sid, recording_url, self.channel.sid)),
            ('uuid_transfer', '%s %s' % (
                self.channel.sid, self.transfer_exten.number,
            )),
        ])

    def test_summary_keeps_line_breaks(self):
        self._post('/pipecat/call-result', {
            'call_uuid': self.channel.sid, 'transcript': 'Caller: Hello',
            'summary': 'Outcome <pending>\nNext step',
        })
        self.call.invalidate_recordset()
        self.assertIn('&lt;pending&gt;', str(self.call.summary))
        self.assertIn('<br', str(self.call.summary))

    def test_retention_setting_removes_processed_audio(self):
        self.settings.set_param('delete_recording_after_transcription', True)
        self._post('/pipecat/call-result', {
            'call_uuid': self.channel.sid, 'transcript': 'Caller: Hello',
        })
        self.assertTrue(self.recording.exists())
        response = self._post('/pipecat/call-result', {
            'call_uuid': self.channel.sid, 'transcript': 'Caller: Hello',
            'summary': 'Said hello',
        })
        self.assertEqual(response.json()['recording_id'], self.recording.id)
        self.assertFalse(self.recording.exists())
        self.call.invalidate_recordset()
        self.assertEqual(self.call.transcript, 'Caller: Hello')

    def test_retention_keeps_the_only_copy_of_the_agent_transcript(self):
        self.settings.set_param('delete_recording_after_transcription', True)
        self.env['connect.recording'].with_context(skip_transcription=True).create({
            'call': self.call.id, 'channel': self.channel.id, 'call_sid': self.channel.sid,
            'sid': self.channel.sid, 'status': 'completed', 'source': 'freeswitch',
            'transcript': 'Human conversation', 'summary': 'Human summary',
        })
        self._post('/pipecat/call-result', {
            'call_uuid': self.channel.sid, 'transcript': 'Caller: Hello',
            'summary': 'Said hello',
        })
        self.call.invalidate_recordset()
        self.assertEqual(self.call.transcript, 'Human conversation')
        self.assertTrue(self.recording.exists())
        self.recording.invalidate_recordset()
        self.assertEqual(self.recording.transcript, 'Caller: Hello')

    def test_transcript_without_agent_recording_preserves_other_segments(self):
        self.recording.write({'sid': self.channel.sid + '__human', 'transcript': 'Human'})
        result = self._post('/pipecat/call-result', {
            'call_uuid': self.channel.sid, 'transcript': 'Bot only',
        }).json()
        self.assertFalse(result['recording_id'])
        self.call.invalidate_recordset()
        self.recording.invalidate_recordset()
        self.assertEqual(self.call.transcript, 'Bot only')
        self.assertEqual(self.recording.transcript, 'Human')

    def test_transfer_stops_on_rejected_command(self):
        with mock.patch.object(type(self.settings), 'freeswitch_api', return_value='-ERR missing') as command:
            response = self._post('/pipecat/transfer', {
                'call_uuid': self.channel.sid, 'agent_id': self.agent.id,
            })
            self.assertFalse(response.json()['ok'])
            command.assert_called_once()
            self.assertFalse(self._post('/pipecat/hangup', {'call_uuid': self.channel.sid}).json()['ok'])

    def test_rejects_malformed_control_messages(self):
        for payload in ([], {'call_uuid': 'leg other'}):
            self.assertEqual(self._post('/pipecat/hangup', payload).status_code, 400)
