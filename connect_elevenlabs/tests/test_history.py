import base64
import hashlib
import hmac
import json
import time
from datetime import timedelta, timezone
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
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

    def test_campaign_recipient_survives_an_ambiguous_number(self):
        contacts = self.env['res.partner'].create([
            {'name': 'First at this number', 'phone': '+15553330000'},
            {'name': 'Second at this number', 'phone': '+15553330000'}])
        rec = self.sessions.create({'uid': 'conv_history', 'agent': self.agent.id, 'status': 'initiated',
                                    'company_id': self.agent.company_id.id, 'partner': contacts[0].id})
        self.sessions._ingest(self.agent, self.detail)
        self.assertTrue(rec.call)
        self.assertFalse(rec.call.partner)
        self.assertEqual(rec.partner, contacts[0])

    def test_recovery_dates_calls_and_recordings_by_provider_start(self):
        started = fields.Datetime.now() - timedelta(days=4, minutes=23)
        stamp = int(started.replace(tzinfo=timezone.utc).timestamp())
        detail = dict(self.detail, metadata=dict(self.detail['metadata'], start_time_unix_secs=stamp))
        rec = self.sessions.with_context(tz='Asia/Tokyo')._ingest(self.agent, detail, 'history')
        self.assertEqual(rec.started_at, started)
        self.assertEqual(rec.call.create_date, started)
        self.assertEqual(rec.call.started_at, started)
        self.assertEqual(rec.recording.start_time, started)
        self.assertEqual(self.calls.search([('id', '=', rec.call.id), ('create_date', '=', started)]), rec.call)
        self.sessions._ingest(self.agent, detail, 'history')
        self.assertEqual(rec.call.create_date, started)
        self.assertEqual(rec.recording.start_time, started)

    def test_recovery_preserves_carrier_ledger_date(self):
        call = self.calls.create({'caller': '101', 'called': '777', 'elevenlabs_agent': self.agent.id})
        original = call.create_date
        self.env['connect.channel'].create({'sid': 'provider-leg', 'call': call.id})
        phone = dict(self.detail['metadata']['phone_call'], call_sid='provider-leg')
        meta = dict(self.detail['metadata'], phone_call=phone, start_time_unix_secs=int(time.time()) - 86400)
        rec = self.sessions._ingest(self.agent, dict(self.detail, metadata=meta), 'history')
        self.assertEqual(rec.call, call)
        self.assertNotEqual(rec.started_at, original)
        self.assertEqual(rec.call.create_date, original)
        self.assertEqual(rec.recording.start_time, original)

    def test_recovering_a_live_conversation_keeps_its_call_open(self):
        base = {'caller': '+15553330000', 'called': '+15552220000', 'direction': 'incoming',
                'status': 'in-progress', 'elevenlabs_agent': self.agent.id}
        carrier = self.calls.create(base)
        self.env['connect.channel'].create({'sid': 'carrier-leg', 'call': carrier.id})
        native = self.calls.create(dict(base, elevenlabs_native=True, elevenlabs_call_sid='native-leg'))
        # The carrier reports the status of its own leg. ElevenLabs closes a native call.
        for call, sid, closed in ((carrier, 'carrier-leg', 'in-progress'), (native, 'native-leg', 'completed')):
            tool = {'call_id': call.id, 'channel_sid': sid}
            phone = dict(self.detail['metadata']['phone_call'], direction='inbound', call_sid=sid)
            live = dict(self.detail, conversation_id='conv_' + sid,
                        metadata=dict(self.detail['metadata'], phone_call=phone))
            for status in ('initiated', 'in-progress'):
                rec = self.sessions._ingest(self.agent, dict(live, status=status), 'history')
                self.assertFalse(rec.call)
                self.assertEqual(call.status, 'in-progress')
                self.assertFalse(call.elevenlabs_conversation_id)
                # The agent keeps using its tools until the conversation ends.
                self.assertEqual(self.calls._elevenlabs_tool_call(tool), call)
            rec = self.sessions._ingest(self.agent, dict(live, status='done'), 'history')
            self.assertEqual(rec.call, call)
            self.assertEqual((call.status, call.elevenlabs_conversation_id), (closed, 'conv_' + sid))
            self.assertFalse(self.calls._elevenlabs_tool_call(tool))

    def test_voicemail_detection_keeps_the_call_open(self):
        call = self.calls.create({'caller': '+15552220000', 'called': '+15553330000', 'direction': 'outgoing',
                                  'status': 'in-progress', 'elevenlabs_agent': self.agent.id,
                                  'elevenlabs_native': True, 'elevenlabs_call_sid': 'voicemail-leg'})
        phone = dict(self.detail['metadata']['phone_call'], call_sid='voicemail-leg')
        rec = self.sessions._ingest(self.agent, {
            'agent_id': 'agent_history', 'conversation_id': 'conv_history', 'result': 'machine',
            'metadata': {'phone_call': phone}}, 'answering_machine_detection')
        self.assertFalse(rec.call)
        self.assertEqual(call.status, 'in-progress')
        detail = dict(self.detail, metadata=dict(self.detail['metadata'], phone_call=phone))
        with patch.object(type(self.calls), '_match_call_records', autospec=True) as match:
            self.sessions._ingest(self.agent, detail)
            self.sessions._ingest(self.agent, detail)
            match.assert_called_once()
        self.assertEqual((rec.call, call.status), (call, 'completed'))

    def test_text_that_postgresql_rejects_is_cleaned(self):
        data = dict(self.detail, transcript=[{'role': 'agent', 'message': 'Bad\x00 text \ud83d \U0001f600'}])
        self.assertEqual(self._post('post_call_transcription', data).status_code, 200)
        self.events._cron_process()
        rec = self.sessions.search([('uid', '=', 'conv_history')])
        self.assertIn('Bad text ? \U0001f600', rec.transcript)

    def test_deliveries_are_claimed_one_at_a_time(self):
        for number in range(3):
            self.events._accept({'data': dict(self.detail, conversation_id='conv_%s' % number)})
        self.events._cron_process(limit=2)
        events = self.events.search([('conversation_uid', 'like', 'conv_')], order='id')
        self.assertEqual(events.mapped('state'), ['done', 'done', 'pending'])

    def test_scheduled_job_commits_every_finished_delivery(self):
        # Odoo 15 starts a job with ``lastcall`` in the context and without ``cron_id``.
        for number in range(2):
            self.events._accept({'data': dict(self.detail, conversation_id='conv_job_%s' % number)})
        with patch.object(type(self.env.cr), 'commit', autospec=True) as commit:
            self.events.with_context(lastcall=None)._cron_process()
        self.assertEqual(commit.call_count, 2)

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

    def test_delivery_minimizes_content_before_commit_and_on_recovery(self):
        self.settings.set_param('elevenlabs_store_audio', False)
        data = dict(self.detail, full_audio='never-store-audio', audio_url='https://invalid.example/private',
                    conversation_initiation_client_data={'dynamic_variables': {
                        'sip_connect_call_ref': '11', 'sip_connect_channel_sid': 'channel',
                        'internal_secret': 'private-information', 'customer_data': 'private-information',
                    }}, transcript=[{
                        'role': 'user', 'message': 'Hello', 'original_message': 'private-information',
                        'tool_calls': [{'tool_id': 'tool', 'tool_name': 'lookup', 'params_as_json': 'private-information',
                                        'tool_details': {'headers': {'Authorization': 'private-information'}}}],
                        'tool_results': [{'tool_id': 'tool', 'result_value': 'private-information', 'is_error': False}],
                        'file_input': {'file_id': 'file', 'original_filename': 'letter.txt', 'url': 'private-information'},
                    }])
        event = self.events.browse(self.events._accept({'data': data}))
        payload = json.dumps(event.payload)
        for text in ['private-information', 'never-store-audio', 'invalid.example']:
            self.assertNotIn(text, payload)
        self.assertIn('sip_connect_channel_sid', payload)
        event._try_process()
        self.assertEqual(event.state, 'done')
        rec = self.sessions._ingest(self.agent, data)
        self.assertIn('lookup', rec.tool_activity)
        self.assertNotIn('private-information', rec.tool_activity)
        self.assertFalse(rec.audio)
        self.assertEqual(rec.file_metadata, {'file': 'letter.txt'})

    def test_published_privacy_and_changed_retention_prevent_recovery(self):
        rec = self.sessions._ingest(self.agent, self.detail)
        self.agent.published_zero_retention = True
        self.agent.zero_retention = False
        self.assertFalse(self.events._accept({'data': self.detail}))
        with self.assertRaises(ValidationError):
            rec.action_refresh()
        self.sessions._cron_retention()
        self.assertTrue(rec.purged)
        self.agent.published_zero_retention = False
        rec = self.sessions.create({'agent': self.agent.id, 'company_id': self.agent.company_id.id,
                                    'uid': 'chat', 'started_at': fields.Datetime.now() - timedelta(days=2)})
        self.assertTrue(rec.expires_at)
        self.settings.set_param('elevenlabs_retention_days', 1)
        self.sessions._cron_retention()
        self.assertTrue(rec.purged)

    def test_receipts_survive_cleanup_and_cannot_be_forged(self):
        manager = new_test_user(self.env, login='el_receipt_admin', groups='connect.group_admin')
        event = self.events.create({'fingerprint': 'test-uncertain', 'event_type': 'api', 'state': 'unknown'})
        self.env.cr.execute("UPDATE connect_elevenlabs_event SET create_date=NOW()-INTERVAL '10 days' WHERE id=%s",
                            (event.id,))
        self.sessions._cron_retention()
        self.assertTrue(event.exists())
        with self.assertRaises(AccessError):
            event.with_user(manager).write({'state': 'done'})
        with self.assertRaises(AccessError):
            event.with_user(manager).create({'fingerprint': 'mock', 'event_type': 'history'})
        with self.assertRaises(ValidationError):
            event.with_user(manager).unlink()
        event.with_user(manager).action_reconciled()
        self.sessions._cron_retention()
        self.assertFalse(event.exists())

    def test_repeated_agent_ids_and_call_sid_collisions(self):
        with self.assertRaises(ValidationError):
            self.agent.copy({'agent_uid': self.agent.agent_uid})
        data = dict(self.detail, metadata={'phone_call': dict(self.detail['metadata']['phone_call'], call_sid='leg')})
        rec = self.sessions._ingest(self.agent, data)
        with self.assertRaises(ValidationError):
            self.sessions._ingest(self.agent, dict(data, conversation_id='other'))
        self.assertEqual(rec.call.elevenlabs_conversation_id, rec.uid)

    def test_private_files_follow_the_linked_call_and_are_removed(self):
        reader = new_test_user(self.env, login='el_files_reader', groups='base.group_user,connect.group_user')
        rec = self.sessions._ingest(self.agent, self.detail)
        rec.file_metadata = {'file': 'sample.txt'}
        with patch.object(type(self.settings), '_elevenlabs_api') as factory:
            factory.return_value.request.return_value = b'private'
            rec.action_fetch_files()
            rec.action_fetch_files()
            factory.return_value.request.assert_called_once()
        file = rec.attachment_ids
        self.assertFalse(file.public)
        with self.assertRaises(AccessError):
            file.with_user(reader).read(['datas'])
        rec.call.caller_user = reader
        self.assertTrue(file.with_user(reader).read(['datas'])[0]['datas'])
        rec.unlink()
        self.assertFalse(file.exists())
