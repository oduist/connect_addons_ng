import base64
import hashlib
import hmac
import json
import time
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tests import HttpCase, new_test_user, tagged

from ..api.client import ProviderError


@tagged('post_install', '-at_install')
class TestHistory(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('elevenlabs_enabled', True)
        cls.settings.set_param('elevenlabs_store_audio', True)
        cls.settings.set_param('elevenlabs_post_call_webhook_secret', 'test-signing')
        cls.agent = cls.env['connect.elevenlabs_agent'].sudo().create({
            'name': 'History', 'agent_uid': 'agent_history'})
        cls.events = cls.env['connect.elevenlabs_event'].sudo()
        cls.sessions = cls.env['connect.elevenlabs_conversation'].sudo()
        cls.calls = cls.env['connect.call'].sudo()
        cls.detail = {
            'agent_id': 'agent_history', 'conversation_id': 'conv_history', 'status': 'done',
            'transcript': [{'role': 'user', 'message': 'Hello', 'time_in_call_secs': 1}],
            'analysis': {'call_successful': 'failure', 'transcript_summary': 'Spoke to a customer.'},
            'metadata': {'phone_call': {'direction': 'outbound', 'agent_number': '+15552220000',
                                       'external_number': '+15553330000', 'call_result': 'answered'},
                         'call_duration_secs': 12, 'cost': 45},
        }

    def _post(self, kind, data, offset=0, secret='test-signing'):
        body = json.dumps({'type': kind, 'data': data}).encode()
        timestamp = str(int(time.time()) + offset)
        mac = hmac.new(secret.encode(), timestamp.encode() + b'.' + body, hashlib.sha256).hexdigest()
        return self.url_open('/connect_elevenlabs/post_call', data=body, headers={
            'Content-Type': 'application/json', 'ElevenLabs-Signature': 't=%s, v0=%s' % (timestamp, mac),
        })

    def test_signed_delivery_dedup_and_recovery(self):
        audio = {'agent_id': self.agent.agent_uid, 'conversation_id': 'conv_history',
                 'full_audio': base64.b64encode(b'audio').decode()}
        self.assertEqual(self._post('post_call_audio', audio, secret='incorrect').status_code, 401)
        self.assertEqual(self._post('post_call_audio', audio, offset=-7200).status_code, 401)
        self.assertEqual(self._post('post_call_audio', dict(audio, agent_id='other')).status_code, 403)
        self.assertEqual(self._post('unsupported', audio).status_code, 400)
        for _ in range(2):
            self.assertEqual(self._post('post_call_audio', audio).status_code, 200)
        pending = self.events.search([('conversation_uid', '=', 'conv_history')])
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending.state, 'pending')
        self.events._cron_process()
        self.assertFalse(pending.payload)
        rec = self.sessions.search([('uid', '=', 'conv_history')])
        self.assertEqual(base64.b64decode(rec.audio), b'audio')
        self.assertFalse(rec.call)
        self.assertEqual(self._post('post_call_transcription', self.detail).status_code, 200)
        self.events._cron_process()
        self.sessions._ingest(self.agent, self.detail, 'history')
        self.assertEqual(rec.call.direction, 'outgoing')
        self.assertEqual(rec.call.called, '+15553330000')
        self.assertEqual((rec.cost, rec.result, rec.call.status), (45, 'failure', 'completed'))
        self.assertIn('Hello', rec.transcript)
        self.assertEqual(self.calls.search_count([('elevenlabs_conversation_id', '=', 'conv_history')]), 1)
        self.assertEqual(self.env['connect.recording'].search_count([('call', '=', rec.call.id)]), 1)

    def test_lite_event_retries_without_acknowledging_processing(self):
        event = self.events.browse(self.events._accept({'data': {
            'conversation_id': 'conv_history', 'agent_id': self.agent.agent_uid}}))
        with patch.object(type(self.settings), '_elevenlabs_api') as factory:
            factory.return_value.request.side_effect = [ProviderError('get_conversation_history_route', 503), self.detail]
            self.events._cron_process()
            self.assertEqual(event.state, 'retry')
            self.assertTrue(event.payload)
            event.action_retry()
            self.events._cron_process()
            self.assertEqual(event.state, 'done')
            self.assertFalse(event.payload)
            self.assertEqual(factory.return_value.request.call_count, 2)

    def test_failure_and_text(self):
        failure = {'agent_id': 'agent_history', 'conversation_id': 'conv_failure', 'failure_reason': 'busy',
                   'metadata': {'type': 'sip', 'body': {'to_number': '+12125550230', 'from_number': '+12125550000'}}}
        rec = self.sessions._ingest(self.agent, failure, 'call_initiation_failure')
        self.assertEqual((rec.call.status, rec.call.direction), ('busy', 'outgoing'))
        text = self.sessions._ingest(self.agent, dict(self.detail, metadata={'text_only': True}))
        self.assertFalse(text.call)
        self.assertEqual(text.channel, 'chat')

    def test_no_arbitrary_call_reference(self):
        unrelated = self.calls.create({'caller': '123'})
        data = dict(self.detail, conversation_initiation_client_data={'dynamic_variables': {
            'call_id': str(unrelated.id), 'sip_connect_call_ref': str(unrelated.id)}})
        rec = self.sessions._ingest(self.agent, data)
        self.assertNotEqual(rec.call, unrelated)

    def test_company_and_ledger_access(self):
        reader = new_test_user(self.env, login='el_history_reader', groups='connect.group_user')
        rec = self.sessions._ingest(self.agent, self.detail)
        visible = self.sessions.with_user(reader)
        self.assertFalse(visible.search([('id', '=', rec.id)]))
        rec.call.caller_user = reader
        self.assertEqual(visible.search([('id', '=', rec.id)]), rec)
        with self.assertRaises(AccessError):
            rec.with_user(reader).action_purge()
        with self.assertRaises(AccessError):
            self.events.with_user(reader).search([])
        other = self.env['res.company'].create({'name': 'Separate history'})
        rec.company_id = other
        self.assertFalse(visible.search([('id', '=', rec.id)]))
        rec.company_id = self.agent.company_id
        rec.call = False
        self.assertFalse(visible.search([('id', '=', rec.id)]))
        rec.message = self.env['connect.message'].create({
            'sender_user': reader.id, 'from_number': '111', 'to_number': '222', 'body': 'Test chat'})
        self.assertEqual(visible.search([('id', '=', rec.id)]), rec)

    def test_retention_and_redelivery(self):
        self.agent.zero_retention = True
        self.assertFalse(self.events._accept({'data': self.detail}))
        self.agent.zero_retention = False
        rec = self.sessions._ingest(self.agent, self.detail)
        rec.expires_at = fields.Datetime.now() - timedelta(hours=1)
        self.sessions._cron_retention()
        self.assertTrue(rec.purged)
        self.assertFalse(rec.call.elevenlabs_summary)
        self.assertFalse(rec.recording.elevenlabs_transcript)
        self.sessions._ingest(self.agent, self.detail)
        self.assertFalse(rec.transcript)

    def test_audio_url_uses_only_official_endpoint(self):
        record = self.events.browse(self.events._accept({
            'type': 'post_call_audio', 'data': {'conversation_id': 'conv_history', 'agent_id': 'agent_history',
                                               'audio_url': 'https://other.invalid/private'}}))
        with patch.object(type(self.settings), '_elevenlabs_api') as factory:
            factory.return_value.request.return_value = b'mp3'
            record._try_process()
            factory.return_value.request.assert_called_once_with(
                'get_conversation_audio_route', {'conversation_id': 'conv_history'}, binary=True)
        self.assertEqual(record.state, 'done')
