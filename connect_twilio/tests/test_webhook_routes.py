"""Exercise the actual HTTP dispatch and the effects of signed Twilio callbacks."""
from odoo.addons.connect import compat
import json
from unittest.mock import patch
from uuid import uuid4
from xml.etree import ElementTree

from twilio.request_validator import RequestValidator
from twilio.rest import Client

from odoo.addons.connect.system_parameters import set_system_param
from odoo.tests import HttpCase, new_test_user, tagged

from .common import PatcherCase, fixture_number, response
from .test_event_stream import delivery
from .test_live_voice import utterance
from ..models.stream_payload import EVENT, MESSAGE, STREAM


@tagged('post_install', '-at_install')
class TestWebhookRoutes(PatcherCase, HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.account = 'AC' + uuid4().hex
        cls.token = uuid4().hex
        cls.validator = RequestValidator(cls.token)
        for key, value in (
                ('twilio_signature_mode', 'token'), ('twilio_auto_sync', False),
                ('account_sid', cls.account), ('auth_token', cls.token),
                ('twilio_verify_requests', True), ('twilio_sdk_messages', True)):
            cls.settings.set_param(key, value)
        set_system_param(cls.env, 'connect.api_url', 'https://calls.example.org/')
        cls.settings.invalidate_cache(['api_url'])
        cls.source, cls.target = fixture_number(91), fixture_number(92)

    def setUp(self):
        super().setUp()
        self.client = Client(self.account, self.token)
        self.startPatcher(patch.object(type(self.settings), 'get_client', return_value=self.client))
        self.http = self.startPatcher(patch.object(
            self.client.http_client, 'request', side_effect=AssertionError('Unexpected REST request')))
        self.voice = dict(AccountSid=self.account, CallSid='CA' + uuid4().hex, CallStatus='in-progress',
                          From=self.source, Caller=self.source, To=self.target, Called=self.target,
                          Direction='inbound')

    def _post(self, path, form, *, signed=True, code=200, validator=None):
        url = self.base_url() + '/twilio/webhook/' + path
        headers = {}
        payload = form
        if path.startswith('streams/') or path in ('voice_message', 'link_event', 'batch_transcription'):
            headers['Content-Type'] = 'application/json'
            payload = json.dumps(form)
            url += '?bodySHA256=' + self.validator.compute_hash(payload)
            form = {}
        if signed:
            headers['X-Twilio-Signature'] = (validator or self.validator).compute_signature(
                url.replace('http:', 'https:'), form)
        result = self.url_open(url, data=payload, headers=headers)
        self.assertEqual(result.status_code, code, path)
        return result.text

    def test_signed_live_caption_requires_current_leg_and_sequence(self):
        agent = new_test_user(self.env, login='live-hooks', groups='base.group_user,connect.group_user')
        leg = self._root()
        leg.write(dict(caller_user=agent.id, status='in-progress'))
        leg.call.caller_user = agent
        self.settings.set_param('twilio_live_enabled', True)
        self.env['connect.twilio.voice.profile'].create(dict(
            name='Test', operator_ids=[(6, 0, [agent.id])], enabled=True, approval='Test'))
        call = leg.call.with_user(agent)
        root, peer, profile, approval = call._live_plan()
        rec = self.env['connect.twilio.voice.session']._reserve(call, root, peer, profile, approval)
        rec._save(dict(sid='GT' + uuid4().hex, state='active'))
        path = 'live/%s' % rec.id
        form = utterance(rec, 13, 'Order 94')
        self.assertEqual(self._post(path, form), 'OK')
        self._post(path, form)
        self._post(path, dict(form, CallSid='CA' + uuid4().hex), code=403)
        self._post(path, dict(form, SequenceId='invalid'), code=400)
        compat.invalidate_recordset(rec)
        self.assertEqual([x['phrase'] for x in rec.lines], ['Order 94'])
        self._post(path, dict(form, TranscriptionEvent='transcription-stopped', SequenceId='14'))
        self._post(path, form)
        compat.invalidate_recordset(rec)
        self.assertFalse(rec.lines or rec.reservation)
        self.settings.set_param('twilio_verify_requests', False)
        self._post(path, form, code=403)
        self.http.assert_not_called()

    def test_only_twilio_json_leaves_json_rpc_dispatch(self):
        """Odoo 15 keeps JSON-RPC for every route outside the Twilio webhooks."""
        headers = {'Content-Type': 'application/json'}
        reply = self.url_open('/web/webclient/version_info', data='{"jsonrpc": "2.0", "id": 7}', headers=headers)
        self.assertEqual(reply.json()['id'], 7)
        # Bodies that JSON-RPC cannot read still reach the signature check.
        for body in ('[]', '{"broken": '):
            reply = self.url_open('/twilio/webhook/voice_message', data=body, headers=headers)
            self.assertEqual((reply.status_code, reply.text), (403, 'Forbidden'))

    def test_signed_usage_threshold_retries_old_and_mismatched_firings(self):
        sid = 'UT' + uuid4().hex
        report = self.env['connect.twilio.usage.report'].create(dict(trigger_name='Spend', trigger_value='10'))
        report._save({'trigger_sid': sid})
        data = dict(AccountSid=self.account, UsageTriggerSid=sid, UsageCategory='totalprice',
                    DateFired='Sun, 01 Feb 2026 10:11:12 +0000', TriggerBy='price', Recurring='monthly',
                    CurrentValue='10.98', TriggerValue='10.000', IdempotencyToken='fixture-1')
        self.assertEqual(self._post('usage', data), 'OK')
        self._post('usage', dict(data, CurrentValue='11.12'))
        self._post('usage', dict(data, DateFired='2026-01-01T10:11:12Z', CurrentValue='12', IdempotencyToken='older'))
        compat.invalidate_recordset(report)
        self.assertEqual(report.trigger_observed, '10.98')
        self.assertNotEqual(report.trigger_last_token, 'fixture-1')
        for change in (dict(TriggerValue='4'), dict(UsageCategory='sms'), dict(TriggerBy='count'),
                       dict(UsageTriggerSid='UT' + uuid4().hex), dict(CurrentValue='NaN'), dict(DateFired='bad'),
                       dict(IdempotencyToken='')):
            self._post('usage', dict(data, **change), code=403)
        self._post('usage', dict(data, DateFired='2026-03-01T10:11:12Z', CurrentValue='12', IdempotencyToken='next'))
        compat.invalidate_recordset(report)
        self.assertEqual(report.trigger_observed, '12')
        self.settings.set_param('twilio_verify_requests', False)
        self._post('usage', data, code=403)
        self.http.assert_not_called()

    def test_consent_requires_an_authentic_event(self):
        service = 'MG' + uuid4().hex
        data = dict(From=self.source, To=self.target, SmsStatus='received', Body='custom',
                    MessageSid='SM' + uuid4().hex, AccountSid=self.account, MessagingServiceSid=service,
                    OptOutType='STOP')
        records = self.env['connect.twilio.messaging.consent']
        domain = [('account_sid', '=', self.account), ('recipient', '=', self.source)]
        self._post('message', data, signed=False, code=403)
        self.assertFalse(records.search(domain))
        for _ in range(2):
            self.assertNotIn('<Message', self._post('message', data))
        self.assertEqual(set(records.search(domain).mapped('sender')), {self.target, service})
        data.update(OptOutType='START', MessageSid='SM' + uuid4().hex)
        self._post('message', data, signed=False, code=403)
        self.assertEqual(set(records.search(domain).mapped('decision')), {'opt-out'})
        self._post('message', data)
        self.assertEqual(set(records.search(domain).mapped('decision')), {'opt-in'})

    def _stream(self):
        stream = self.env[STREAM].create({'enabled': True})
        stream._save(dict(sink_sid='DG' + uuid4().hex, subscription_sid='DF' + uuid4().hex,
                          subscribed={MESSAGE + 'delivered': 8}))
        return stream, 'streams/%d' % stream.id

    def test_signed_stream_batch_ignores_duplicate_and_rejects_mixed_accounts(self):
        stream, path = self._stream()
        sid = 'SM' + uuid4().hex
        msg = self.env['connect.message'].create(dict(
            message_sid=sid, account_sid=self.account, from_number=self.source, to_number=self.target,
            sender_user=self.env.user.id, status='delivered', message_type='sms'))
        data = delivery(self.account, sid, MESSAGE + 'delivered', body='Not in the journal', to=self.target)
        other = delivery('AC' + uuid4().hex, sid, MESSAGE + 'delivered')
        journal = self.env[EVENT]
        domain = [('stream_id', '=', stream.id)]
        self._post(path, [data, other], code=403)
        self.assertFalse(journal.search(domain))
        self._post(path, [data, data])
        self._post(path, data)
        event = journal.search(domain)
        self.assertEqual(event.message_id, msg)
        self.assertEqual(event.outcome, 'match')
        self.assertNotIn('Not in the journal', str(event.read()))
        self.assertNotIn(self.target, str(event.read([key for key, field in event._fields.items() if field.store], load=None)))
        self._post(path, [dict(data, id='invalid')], code=400)
        self.settings.set_param('twilio_verify_requests', False)
        self._post(path, data, code=403)
        self.http.assert_not_called()

    def _routes(self):
        _stream, path = self._stream()
        yield path, delivery(self.account, 'SM' + uuid4().hex, MESSAGE + 'delivered')
        for path in (
                'domain', 'callstatus', 'usage', 'live/1', 'voice_message', 'link_event', 'batch_transcription', 'amd', 'callflow/1/manager',
                'conference/1/event', 'conference/1/leg/1', 'conference/1/recording', 'number',
                'outgoing_callerid', 'callflow/1/gather', 'vm_recordingstatus', 'recordingstatus',
                'connect.user/call_action/1', 'connect.twilio.callflow/call_action/1',
                'connect.callflow/call_action/1', 'callaction', 'twiml/1', 'message', 'message_status',
                'queue/1/render_wait_app', 'queue/1/on_action', 'queue/1/answer/1', 'queue/1/leg_status/1',
                'queue/1/bridge/1', 'queue/1/digit/1', 'queue/1/redirect/1'):
            data = {'account_sid': self.account} if path == 'link_event' else self.voice
            if path == 'batch_transcription':
                data = {'accountId': self.account}
            yield path, data

    def test_require_signature_and_account_on_every_route(self):
        # No record lookup, TwiML rendering or network access before authentication.
        for path, data in self._routes():
            account_key = {'link_event': 'account_sid', 'batch_transcription': 'accountId'}.get(path, 'AccountSid')
            with self.subTest(path=path, check='unsigned'):
                self._post(path, data, signed=False, code=403)
            with self.subTest(path=path, check='foreign_account'):
                foreign = 'AC' + uuid4().hex
                payload = (dict(data, data=dict(data['data'], accountSid=foreign)) if path.startswith('streams/')
                           else {**data, account_key: foreign})
                self._post(path, payload, code=403)
        self.http.assert_not_called()

    def test_reject_incorrect_signature_on_every_route(self):
        wrong = RequestValidator(uuid4().hex)
        for path, data in self._routes():
            with self.subTest(path=path):
                self._post(path, data, validator=wrong, code=403)
        self.http.assert_not_called()

    def _app(self):
        return self.env['connect.twilio.twiml'].create({
            'name': 'HTTP test', 'twiml': '<Response><Say>Selected destination</Say></Response>'})

    def test_did_gather_and_legacy_dial_action(self):
        app = self._app()
        exten = self.env['connect.twilio.exten'].create({
            'number': str(uuid4().int % 10000000 + 10000000), 'dst': 'connect.twilio.twiml,%s' % app.id})
        flow = self.env['connect.twilio.callflow'].create({
            'name': 'HTTP test', 'gather_input': True, 'voicemail_enabled': True,
            'voicemail_prompt': 'Please leave a message',
            'choices': [(0, 0, {'choice_digits': '3', 'exten': exten.id, 'speech': 'sales'})]})
        self.env['connect.twilio.number'].create({
            'phone_number': self.target, 'destination': 'callflow', 'callflow': flow.id,
            'twilio_account_sid': self.account})
        initial = ElementTree.fromstring(self._post('number', self.voice))
        path = 'callflow/%s/gather' % flow.id
        self.assertIn('/twilio/webhook/' + path, initial.find('Gather').get('action'))
        for answer in (dict(Digits='3'), dict(SpeechResult='sales')):
            twiml = ElementTree.fromstring(self._post(path, dict(self.voice, **answer)))
            self.assertEqual(twiml.findtext('Say'), 'Selected destination')
        for model in ('connect.twilio.callflow', 'connect.callflow'):
            path = '%s/call_action/%s' % (model, flow.id)
            reply = ElementTree.fromstring(self._post(path, dict(self.voice, DialCallStatus='busy')))
            self.assertIn('/twilio/webhook/vm_recordingstatus', reply.find('Record').get('recordingStatusCallback'))
            self.assertEqual(reply.findtext('Say'), flow.voicemail_prompt)
        self.assertIsNotNone(ElementTree.fromstring(self._post('callaction', self.voice)).find('Hangup'))
        self.assertEqual(self.env['connect.channel'].search_count([('sid', '=', self.voice['CallSid'])]), 1)
        self.http.assert_not_called()

    def test_caller_id_verification_only_updates_the_local_request(self):
        number = self.env['connect.twilio.outgoing_callerid'].create({
            'number': self.target, 'friendly_name': 'HTTP test', 'validation_code': '251043'})
        sid = 'PN' + uuid4().hex
        reply = dict(self.voice, VerificationStatus='success', OutgoingCallerIdSid=sid)
        self._post('outgoing_callerid', reply)
        self._post('outgoing_callerid', dict(reply, OutgoingCallerIdSid='PN' + uuid4().hex))
        compat.invalidate_recordset(number)
        self.assertEqual((number.status, number.sid, number.twilio_account_sid), ('validated', sid, self.account))
        self.assertFalse(number.validation_code)
        self.http.assert_not_called()

    def _root(self):
        leg = self.env['connect.channel'].create({
            'sid': self.voice['CallSid'], 'status': 'ringing', 'technical_direction': 'inbound',
            'twilio_account_sid': self.account, 'called': self.target, 'caller': self.source})
        self.env['connect.call'].process_call_event(leg)
        return leg

    def test_conference_progress_and_recording_callbacks(self):
        leg = self._root()
        room = self.env['connect.twilio.conference'].create({
            'root_id': leg.id, 'customer_id': leg.id, 'call_id': leg.call.id,
            'account_sid': self.account, 'caller_id': self.target, 'record': True, 'sid': 'CF' + uuid4().hex})
        leg.write({'twilio_room_id': room.id, 'twilio_role': 'customer', 'twilio_label': uuid4().hex})
        root = 'conference/%s/' % room.id
        path = root + 'leg/%s' % leg.id
        self._post(path, dict(self.voice, CallSid='CA' + uuid4().hex), code=403)
        self._post(path, dict(self.voice, SequenceNumber='3'))
        self._post(path, dict(self.voice, CallStatus='ringing', SequenceNumber='2'))
        compat.invalidate_recordset(leg)
        self.assertEqual((leg.status, leg.twilio_sequence), ('in-progress', 4))
        recording = dict(AccountSid=self.account, ConferenceSid=room.sid,
                         RecordingSid='RE' + uuid4().hex, RecordingStatus='in-progress')
        self._post(root + 'recording', dict(recording, ConferenceSid='CF' + uuid4().hex), code=403)
        self._post(root + 'recording', recording)
        self._post(root + 'recording', dict(recording, RecordingStatus='absent'))
        self._post(root + 'recording', recording)
        compat.invalidate_recordset(room)
        self.assertEqual((room.recording_sid, room.recording_status), (recording['RecordingSid'], 'absent'))
        self.http.assert_not_called()

    def test_recording_lookup_retry_then_replay(self):
        leg = self._root()
        sid = 'RE' + uuid4().hex
        source = 'https://api.twilio.com/2010-04-01/Accounts/%s/Recordings/%s' % (self.account, sid)
        body = dict(self.voice, RecordingSid=sid, RecordingStatus='completed',
                    RecordingUrl='https://invalid.example/file', RecordingDuration='999')
        remote = dict(account_sid=self.account, sid=sid, call_sid=leg.sid, source='DialVerb',
                      media_url=source, duration='16', status='completed')
        self.http.side_effect = [TimeoutError(), response(remote)]
        for code in (503, 200, 200):
            self._post('recordingstatus', body, code=code)
        saved = self.env['connect.recording'].search([('sid', '=', sid)])
        self.assertEqual((saved.call, saved.channel, saved.media_url, saved.duration), (leg.call, leg, source, 16))
        self.assertEqual(self.http.call_count, 2)

    def test_signed_missing_recording_keeps_only_metadata(self):
        leg = self._root()
        data = dict(self.voice, RecordingSid='RE' + uuid4().hex, RecordingStatus='failed', ErrorCode='16115',
                    RecordingUrl='https://invalid.example/private')
        self._post('recordingstatus', data, signed=False, code=403)
        self.assertFalse(leg.call.recording_ids)
        self._post('recordingstatus', data)
        self._post('recordingstatus', data)
        compat.invalidate_recordset(leg.call)
        rec = leg.call.recording_ids
        self.assertEqual((rec.status, rec.twilio_audio_error), ('failed', '16115'))
        self.assertFalse(rec.media_url or rec.recording_widget or rec.transcription_pending)
        self.http.assert_not_called()

    def test_batch_json_is_signed_correlated_and_idempotent(self):
        leg = self._root()
        sid, job = 'RE' + uuid4().hex, 'voice_transcription_' + uuid4().hex[:26]
        config = 'voice_transcriptionconfiguration_' + uuid4().hex[:26]
        selected = dict(accountId=self.account, id=job, sourceId=sid, transcriptionConfigurationId=config,
                        status='completed', sentences=[{'sentenceIndex': 1, 'text': 'Support call'}])
        self._post('batch_transcription', selected, code=503)
        rec = self.env['connect.recording'].with_context(skip_transcription=True).create({
            'twilio_account_sid': self.account, 'twilio_audio_region': 'us1', 'channel': leg.id, 'call': leg.call.id,
            'call_sid': leg.sid, 'sid': sid, 'media_url': 'https://api.twilio.com/audio',
            'twilio_audio_state': 'available', 'twilio_batch_job': job, 'twilio_batch_config': config,
            'twilio_batch_state': 'pending'})
        self._post('batch_transcription', dict(selected, sourceId='RE' + uuid4().hex), code=400)
        self._post('batch_transcription', dict(selected, sentences=[]), code=400)
        self._post('batch_transcription', selected)
        self._post('batch_transcription', selected)
        compat.invalidate_recordset(rec)
        self.assertEqual((rec.twilio_batch_state, rec.transcript), ('text', 'Support call'))
        self.http.assert_not_called()

    def test_queue_leg_answer_and_bridge(self):
        caller = self._root()
        queue = self.env['connect.twilio.queue'].create({'name': 'HTTP bridge'})
        queue._observe_queue(dict(AccountSid=self.account, QueueSid='QU' + uuid4().hex))
        entry = self.env['connect.twilio.queue.entry'].create({'queue_id': queue.id, 'caller_sid': caller.sid})
        leg = self.env['connect.channel'].create({
            'call': caller.call.id, 'parent_sid': caller.sid, 'parent_channel': caller.id,
            'sid': 'CA' + uuid4().hex, 'status': 'queued', 'twilio_account_sid': self.account,
            'twilio_queue_entry_id': entry.id, 'technical_direction': 'outbound-api'})
        path = 'queue/%s/' % queue.id
        agent = dict(self.voice, QueueSid=queue.sid, CallSid=leg.sid, CallStatus='ringing', Direction='outbound-api')
        self._post(path + 'leg_status/%s' % leg.id, dict(agent, SequenceNumber='1'))
        compat.invalidate_recordset(leg)
        self.assertEqual((leg.status, leg.twilio_queue_sequence), ('ringing', 2))
        self.http.side_effect = [response(dict(queue_sid=queue.sid, call_sid=caller.sid, position=1, wait_time=7))]
        answer = self._post(path + 'answer/%s' % leg.id, agent)
        bridge = 'bridge/%s' % entry.id
        dial = ElementTree.fromstring(answer).find('Dial/Queue')
        self.assertEqual(dial.text, queue.name)
        self.assertIn('/twilio/webhook/' + path + bridge, dial.get('url'))
        for seconds in ('8', '15'):
            self._post(path + bridge, dict(self.voice, DequeingCallSid=leg.sid, QueueTime=seconds))
        compat.invalidate_recordset(entry)
        compat.invalidate_recordset(leg)
        self.assertTrue(entry.connected_at)
        self.assertEqual((entry.reserved_sid, entry.wait_seconds, leg.status), (leg.sid, 8, 'in-progress'))
        self.http.assert_called_once()

    def test_queue_exit_requires_matching_decision_and_caller(self):
        queue = self.env['connect.twilio.queue'].create({'name': 'Local exit', 'exit_app': self._app().id})
        entry = self.env['connect.twilio.queue.entry'].create({
            'queue_id': queue.id, 'caller_sid': self.voice['CallSid']})
        path = 'queue/%s/redirect/%s' % (queue.id, entry.id)
        self.assertIn('Hangup', self._post(path, self.voice))
        entry.exit_reason = 'admin'
        self.assertIn('Hangup', self._post(path, dict(self.voice, CallSid='CA' + uuid4().hex)))
        self.assertEqual(ElementTree.fromstring(self._post(path, self.voice)).findtext('Say'), 'Selected destination')
        self.http.assert_not_called()

    def test_whatsapp_location_webhook_requires_verification(self):
        self.settings.set_param('twilio_region', 'us1')
        self.settings.set_param('twilio_wa_locations', True)
        self.env['connect.whatsapp_sender'].create({'number': self.target, 'status': 'ONLINE'})
        body = dict(AccountSid=self.account, MessageSid='SM' + uuid4().hex,
                    From='whatsapp:' + self.source, To='whatsapp:' + self.target, MessageStatus='received',
                    Latitude='47.0255', Longitude='28.8308', Label='Delivery', Address='Desk 7', Body='')
        messages = self.env['connect.message'].sudo()
        domain = [('message_sid', '=', body['MessageSid'])]
        self._post('message', body, signed=False, code=403)
        self._post('message', dict(body, AccountSid='AC' + uuid4().hex), code=403)
        self.assertFalse(messages.search(domain))
        self._post('message', body)
        self._post('message', dict(body, Latitude='0'))
        messages.invalidate_cache()
        record = messages.search(domain)
        self.assertEqual(len(record), 1)
        self.assertEqual(record.twilio_coordinates, '47.0255, 28.8308')
        self.assertEqual(record.twilio_place_name, 'Delivery')
        self.assertEqual(record.twilio_place_label, 'Desk 7')
        self.http.assert_not_called()

    def test_service_receipt_and_replays(self):
        sid = 'SM' + uuid4().hex
        service = 'MG' + uuid4().hex
        message = self.env['connect.message'].sudo().create({
            'account_sid': self.account, 'message_sid': sid, 'to_number': self.target,
            'from_number': 'Awaiting sender', 'messaging_service_sid': service, 'twilio_sender_policy': 'pool',
            'twilio_message_region': 'us1', 'status': 'accepted', 'sender_user': self.env.uid, 'message_type': 'sms'})
        self.assertEqual(message.direction, 'outgoing')
        body = dict(AccountSid=self.account, MessageSid=sid, MessagingServiceSid=service,
                    From=self.source, To=self.target, MessageStatus='delivered')
        for receipt in (body, body, dict(body, MessageStatus='sent'), dict(body, From=fixture_number(93))):
            self._post('message_status', receipt)
        compat.invalidate_recordset(message)
        self.assertEqual((message.status, message.twilio_actual_sender, message.from_number),
                         ('delivered', self.source, self.source))
        events = self.env['connect.twilio.message.event'].search([('message_sid', '=', sid)])
        self.assertCountEqual(events.mapped('status'), ['sent', 'delivered'])
        self.assertTrue(all(e.processed and not e.sender and not e.recipient for e in events))
        self.http.assert_not_called()
