# -*- coding: utf-8 -*-
from odoo.addons.connect import compat
import base64
import json
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urlsplit
from unittest.mock import patch
from xml.etree import ElementTree

from odoo import fields, http, release
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import HttpCase, new_test_user, tagged
from odoo.tools import mute_logger
from .common import PatcherCase

from ..models.utils import format_telnyx_debug_payload


@tagged('post_install', '-at_install')
class TestTelnyxWebhookSignature(PatcherCase, HttpCase):
    """Telnyx signatures are checked against the original request bytes."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from nacl.signing import SigningKey
        cls.signing_key = SigningKey.generate()
        settings = cls.env['connect.settings'].sudo()
        settings.set_param('telnyx_auto_sync', False)
        settings.set_param('telnyx_verify_requests', True)
        settings.set_param('telnyx_public_key', base64.b64encode(
            bytes(cls.signing_key.verify_key)).decode())
        # api_url is a non-stored compute; write the backing config
        # parameter so the value survives cache invalidation.
        cls.env['ir.config_parameter'].sudo().set_param(
            'connect.api_url', 'https://odoo.example.test/')
        cls.texml = cls.env['connect.telnyx.texml'].with_context(
            install_mode=True).create({
                'name': 'Signed Reject',
                'code_type': 'texml',
                'texml': '<Response><Reject /></Response>',
                'sid': 'texml-signed',
            })
        odoo_user = new_test_user(cls.env, login='telnyx_signature_user')
        cls.connect_user = cls.env['connect.user'].with_context(
            no_clear_cache=True, no_telnyx_create=True).create({
                'user': odoo_user.id,
            })
        cls.callflow = cls.env['connect.telnyx.callflow'].create({
            'name': 'Signed salesperson fallback',
            'prompt_message': 'Welcome to the fallback call flow.',
            'route_to_salesperson': True,
        })

    def _post_body(self, path, body, sign=True, content_type='application/x-www-form-urlencoded',
                   extra=None, timestamp=None):
        body = body.encode() if isinstance(body, str) else body
        timestamp = timestamp or str(int(time.time()))
        headers = {'Content-Type': content_type, **(extra or {})}
        if sign:
            signature = self.signing_key.sign(
                timestamp.encode() + b'|' + body).signature
            headers['telnyx-timestamp'] = timestamp
            headers['telnyx-signature-ed25519'] = base64.b64encode(
                signature).decode()
        return self.url_open(path, data=body, headers=headers)

    def _post(self, params, sign=True):
        return self._post_body(
            '/telnyx/webhook/texml/{}'.format(self.texml.id),
            urlencode(params), sign=sign)

    def test_signed_order_callbacks_only_schedule_checks_and_mark_comments(self):
        order = self.env['connect.telnyx.number.order']._new_order('special', 'US', 'local', 1, {})
        order._change(state='submitted', carrier_id='advanced-407', carrier_status='hold', checks=72)
        path = '/telnyx/webhook/number_order'

        def notify(name, event_id, payload, signed=True):
            body = json.dumps({'data': {'id': event_id, 'event_type': name, 'payload': payload}})
            response = self._post_body(path, body, sign=signed, content_type='application/json')
            self.assertEqual(response.status_code, 200)
            self.env.cache.invalidate()

        status = {'order_id': order.carrier_id, 'new_status': 'ordered'}
        comment = {'advanced_order_id': order.carrier_id, 'comment': 'Private carrier content'}
        notify('advanced_order.status_update', 'evt-1', status, False)
        notify('advanced_order.status_update', 'evt-1', {'order_id': 'other'})
        notify('advanced_order.new_comment', 'evt-2', {'order_id': order.carrier_id})
        notify('advanced_order.new_comment', 'evt-2', comment, False)
        self.assertEqual(order.checks, 72)
        self.assertNotIn('comment_notice', order.event_ids.mapped('kind'))
        for _ in range(2):
            notify('advanced_order.status_update', 'evt-1', status)
        self.assertEqual(order.checks, 0)
        self.assertTrue(order.next_check)
        self.assertEqual(order.carrier_status, 'hold')
        self.assertEqual(order.state, 'submitted')
        self.assertEqual(order.event_ids.mapped('kind').count('callback'), 1)
        order._change(state='succeeded', next_check=False)
        for _ in range(2):
            notify('advanced_order.new_comment', 'evt-2', comment)
        self.assertEqual(order.event_ids.mapped('kind').count('comment_notice'), 1)
        self.assertNotIn(comment['comment'], str(order.event_ids.read()))
        self.assertFalse(order.next_check)
        self.assertEqual(order.state, 'succeeded')

    def test_every_webhook_accepts_plain_json(self):
        # Odoo 15 hands application/json to its JSON-RPC layer unless the
        # request factory of this module takes the request first.
        rules = [rule[0] for rule in http._generate_routing_rules(sorted(self.registry._init_modules), False)
                 if rule[0].startswith('/telnyx/webhook/')]
        self.assertGreater(len(rules), 20)
        body = json.dumps({'data': {'event_type': 'test.unknown', 'payload': {}}})
        for rule in rules:
            path = re.sub(r'<int:[^>]+>', '1', re.sub(r'<string:[^>]+>', 'unknown', rule))
            with self.subTest(path=path), mute_logger('odoo.http', 'odoo.addons.connect_telnyx'):
                response = self._post_body(path, body, content_type='application/json')
                self.assertNotIn('jsonrpc', response.text)
                self.assertNotIn('<', path)

    def test_signed_form_webhook_is_accepted(self):
        response = self._post([
            ('To', '+15550001111'), ('From', '+15550002222'),
            ('CallSid', 'signed-call'), ('CallStatus', 'initiated')])
        self.assertEqual(response.status_code, 200)
        self.assertIn('<Reject', response.text)
        self.assertEqual(response.headers['Content-Type'].split(';')[0], 'application/xml')
        self.assertEqual(response.headers['X-Content-Type-Options'], 'nosniff')

    def test_signed_action_ignores_unsigned_dial_failure(self):
        for path in (
            f'callflow/{self.callflow.id}/salesperson_action',
            f'connect.telnyx.callflow/call_action/{self.callflow.id}',
        ):
            with self.subTest(path=path):
                response = self._post_body(
                    f'/telnyx/webhook/{path}?DialCallStatus=busy', 'CallStatus=in-progress')
                self.assertEqual(response.status_code, 200)
                self.assertEqual([node.tag for node in ElementTree.fromstring(response.content)], ['Hangup'])

    def test_gather_passes_only_menu_cursor_from_url(self):
        path = f'/telnyx/webhook/callflow/{self.callflow.id}/gather?attempt=2&silence=1&Digits=9'
        with patch.object(type(self.callflow), '_gather_action', return_value='<Response/>') as gather:
            response = self._post_body(path, 'CallSid=menu-leg')
        self.assertEqual(response.status_code, 200)
        gather.assert_called_once_with(self.callflow.id, {'CallSid': 'menu-leg', 'attempt': '2', 'silence': '1'})

    def test_custom_texml_receives_only_form_fields(self):
        path = f'/telnyx/webhook/texml/{self.texml.id}?CallSid=unsigned'
        with patch.object(type(self.texml), '_render', return_value='<Response/>') as render:
            response = self._post_body(path, 'CallStatus=initiated')
        self.assertEqual(response.status_code, 200)
        render.assert_called_once_with({'CallStatus': 'initiated'})

    def test_unknown_action_and_stale_routes_hang_up_on_retry(self):
        for path in ('res.partner/call_action/1', 'connect.telnyx.callflow/call_action/2147483647',
                     'texml/2147483647'):
            with self.subTest(path=path):
                for _ in range(2):
                    response = self._post_body(f'/telnyx/webhook/{path}', 'DialCallStatus=busy')
                    self.assertEqual(response.status_code, 200)
                    self.assertIsNotNone(ElementTree.fromstring(response.content).find('Hangup'))

    def test_invalid_call_status_form_does_not_create_channel(self):
        for body in ('CallStatus=completed', 'CallSid=bad-leg',
                     'CallSid=bad-leg&CallSid=other&CallStatus=completed',
                     'CallSid=bad-leg&CallStatus=completed&CallDuration=NaN',
                     'CallSid=bad-leg&CallStatus=completed&CallDuration=2147483648'):
            with self.subTest(body=body):
                response = self._post_body('/telnyx/webhook/callstatus', body)
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.content)
        self.assertFalse(self.env['connect.channel'].search_count([('sid', '=', 'bad-leg')]))

    def test_invalid_application_form_hangs_up_before_routing(self):
        route = self.env.ref('connect_telnyx.number_route_call')
        for path in ('number', 'domain', f'texml/{route.id}'):
            for body in ('CallStatus=initiated', 'CallSid=bad-leg&CallDuration=NaN',
                         'CallSid=bad-leg&CallSid=other'):
                with self.subTest(path=path, body=body):
                    response = self._post_body(f'/telnyx/webhook/{path}', body)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual([node.tag for node in ElementTree.fromstring(response.content)], ['Hangup'])
        self.assertFalse(self.env['connect.channel'].search_count([('sid', '=', 'bad-leg')]))

    def test_invalid_recording_event_never_changes_capture_or_mailbox(self):
        with patch.object(type(self.env['connect.recording']), '_on_telnyx_recording_status') as record, \
                patch.object(type(self.env['connect.call']), '_on_telnyx_vm_recording_status') as voicemail:
            for path in ('recordingstatus', 'vm_recordingstatus'):
                for suffix in ('RecordingDuration=2147483648', 'RecordingDuration=NaN',
                               'RecordingSid=other', 'CallSid=other'):
                    body = f'CallSid=leg&RecordingSid=rec&{suffix}'
                    response = self._post_body(f'/telnyx/webhook/{path}', body)
                    self.assertEqual(response.status_code, 200)
                    self.assertFalse(response.content)
            record.assert_not_called()
            voicemail.assert_not_called()

    def test_single_recipient_service_photos_stay_out_of_shared_messages(self):
        recipient = {'phone_number': '+12025550180'}
        payload = {'id': 'photo-1', 'to': recipient, 'from': {'phone_number': '+12025550181'},
                   'text': '12345678', 'media': [{'content_type': 'image/png'}]}

        def receive(**changes):
            body = {'data': {'event_type': 'message.received', 'payload': dict(payload, **changes)}}
            response = self._post_body('/telnyx/webhook/message', json.dumps(body), content_type='application/json')
            self.assertEqual(response.status_code, 200)
            return body

        with patch.object(type(self.env['connect.call']), '_receive_telnyx_photos', return_value=True) as photos, \
                patch.object(type(self.env['connect.message']), '_telnyx_receive', return_value='') as inbox:
            for changes in ({'type': 'MMS'}, {}, {'type': None}, {'type': 'SMS'}, {'type': 'unknown'}):
                with self.subTest(changes=changes):
                    receive(**changes)
                    photos.assert_called_once_with(dict(payload, to=[recipient], type='MMS'))
                    photos.reset_mock()
            receive(type='MMS', direction='outbound')
            receive(type=['MMS'])
            photos.assert_not_called()
            inbox.assert_not_called()
            for channel in ('WhatsApp', 'rcs'):
                body = receive(type=channel)
                inbox.assert_called_once_with(body)
                inbox.reset_mock()
            photos.assert_not_called()

    def test_open_player_after_manual_archive_removal(self):
        self.env['ir.config_parameter'].sudo().set_param(
            'connect_telnyx.provisioning_binding', self.env['connect.settings']._telnyx_installation_key())
        user = self.connect_user.user
        field = 'group_ids' if release.version_info[0] >= 19 else 'groups_id'
        user.write({field: [(4, self.env.ref('connect.group_user').id)]})
        recording = self.env['connect.recording'].with_context(skip_transcription=True).create({
            'sid': 'manual-removal', 'telnyx_recording_id': 'manual-removal', 'called_user': user.id,
        })
        original = f'/connect/recording/{recording.id}'
        recording.with_context(skip_transcription=True).media_url = original
        recording._archive_write('stored', {'mime': 'audio/mpeg', 'generation': '123'})
        player = recording._get_media_src(False)
        self.authenticate(user.login, user.login)
        with patch('odoo.addons.connect_telnyx.models.gcs.read', return_value=b'ID3abcdef') as read:
            first = self.url_open(player, headers={'Range': 'bytes=0-2'}, allow_redirects=False)
            self.assertEqual(first.status_code, 206)
            self.assertEqual(first.content, b'ID3')
            recording._archive_write('removed')
            retry = self.url_open(player, headers={'Range': 'bytes=3-5'}, allow_redirects=False)
            self.assertEqual(retry.status_code, 303)
            self.assertEqual(urlsplit(retry.headers['Location']).path, original)
            recording.media_url = False
            self.assertEqual(self.url_open(player, allow_redirects=False).status_code, 404)
            read.assert_called_once()

    def test_truncated_mms_attachment_is_unavailable(self):
        row = self.env['connect.message'].sudo().create({
            'message_type': 'sms', 'from_number': '+12025550192', 'to_number': '+12025550137',
            'num_media': 1, 'telnyx_mms_state': 'saved', 'telnyx_mms_until': int(time.time()) + 600,
            'telnyx_mms_data': base64.b64encode(b'PK-truncated')})
        self.assertEqual(self.url_open(row._mms_urls('/')[0]).status_code, 404)

    def test_signed_sound_requires_the_original_attachment(self):
        from .test_sound import wav_data

        sound = self.env['connect.telnyx.sound'].create({
            'name': 'Greeting', 'audio': base64.b64encode(wav_data())})
        url = urlsplit(sound._media_url())
        path = url.path + '?' + url.query
        self.assertEqual(self.url_open(path).content, wav_data())
        attachment = self.env['ir.attachment'].sudo().search([
            ('res_model', '=', sound._name), ('res_id', '=', sound.id), ('res_field', '=', 'audio')])
        attachment.ensure_one()
        # Simulate storage damage without writing through the sound model.
        attachment.write({'datas': base64.b64encode(wav_data()[:-2])})
        compat.invalidate_recordset(sound, ['audio'])
        self.assertEqual(self.url_open(path).status_code, 404)
        attachment.unlink()
        compat.invalidate_recordset(sound, ['audio'])
        self.assertEqual(self.url_open(path).status_code, 404)

    def test_malformed_assistant_envelopes_return_json_errors(self):
        for route in ('1/variables', 'insights'):
            for body in ('{"data":[1]}', '{"data":{"payload":"bad"}}',
                         '{"payload":{"telnyx_conversation_id":"invalid/id"}}',
                         '{"payload":{"call_control_id":[]}}', '[' * 1200 + ']' * 1200):
                with self.subTest(route=route, body=body[:40]):
                    response = self._post_body(
                        f'/telnyx/webhook/assistant/{route}', body, content_type='application/json')
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(response.json(), {'error': 'invalid_json'})

    def test_caption_replay_is_not_call_progress(self):
        path = '/telnyx/webhook/callstatus'
        leg = {'CallSid': 'caption-leg', 'CallStatus': 'in-progress'}
        with patch.object(type(self.env['connect.call']), '_on_telnyx_call_status', return_value=1) as status:
            for fragment in (
                {'Transcript': 'Monday', 'TranscriptionTrack': 'inbound', 'IsFinal': 'true'},
                {'TranscriptionText': 'Tuesday', 'TranscriptionSid': 'frag-1', 'TranscriptionStatus': 'completed'},
            ):
                response = self._post_body(path, urlencode(dict(leg, **fragment)))
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.content)
            status.assert_not_called()
            self._post_body(path, urlencode(leg))
            status.assert_called_once_with(leg)

    def test_plain_conversation_and_speech_are_redacted(self):
        for key in ('MessageHistory', 'messages', 'SpeechResult', 'UnstableSpeechResult',
                    'Transcript', 'TranscriptionText'):
            with self.subTest(key=key):
                output = format_telnyx_debug_payload({'nested': [{key: 'private conversation'}]})
                self.assertNotIn('private conversation', output)
                self.assertIn('[redacted]', output)

    def test_pay_forms_do_not_reach_call_or_media_handlers(self):
        form = {'CallSid': 'v3:not-a-call-event', 'CallStatus': 'in-progress',
                'From': '+12025550183', 'To': '+12025550184', 'PaymentConnector': 'test-only',
                'PayResult': 'failed', 'PaymentError': 'private payment error'}
        with patch.object(type(self.env['connect.call']), '_on_telnyx_call_status') as call, \
                patch.object(type(self.texml), '_render') as render:
            for verify in (True, False):
                self.env['connect.settings'].sudo().set_param('telnyx_verify_requests', verify)
                for path in ('callstatus', 'domain', 'recordingstatus', 'texml/%s' % self.texml.id):
                    res = self._post_body('/telnyx/webhook/' + path, urlencode(form), sign=verify)
                    self.assertEqual(res.status_code, 200)
                    self.assertNotIn('private', res.text)
            call.assert_not_called()
            render.assert_not_called()
        self.assertFalse(self.env['connect.channel'].search([('sid', '=', form['CallSid'])]))

    def test_unsigned_form_webhook_is_rejected(self):
        response = self._post([('To', '+15550001111')], sign=False)
        self.assertEqual(response.status_code, 200)
        self.assertIn('Invalid Telnyx request', response.text)

    def _signed_gather(self, sid):
        def menu(key):
            return {'id': key, 'type': 'menu', 'prompt': key, 'input': 'dtmf',
                    'choices': [{'key': '1'}],
                    'exits': {'key:1': 'end', 'invalid': 'end', 'silence': 'end'}}

        graph = [
            {'id': 'start', 'type': 'start', 'exits': {'next': 'intake'}},
            {'id': 'intake', 'type': 'ai_gather', 'prompt': 'Order number?', 'retain': True,
             'answers': [{'name': 'order', 'type': 'string', 'description': 'Keep leading zeros'}],
             'match': 'order', 'equals': '0047',
             'exits': {'matched': 'Workshop', 'collected': 'end', 'incomplete': 'Reception'}},
            menu('Workshop'), menu('Reception'), {'id': 'end', 'type': 'hangup', 'exits': {}}]
        draft = self.callflow.designer_save(graph, {}, 0)
        self.callflow.designer_publish(draft['revision'])
        number = self.env['connect.telnyx.number'].with_context(no_telnyx_create=True).create({
            'phone_number': '+12025550168', 'destination': 'callflow',
            'callflow': self.callflow.id, 'routing_company_id': self.env.company.id})
        identity = {'CallSid': sid, 'From': '+12025550169', 'To': number.phone_number,
                    'AccountSid': 'qa-account', 'ConnectionId': '12345'}
        response = self._post_body('/telnyx/webhook/number', urlencode(dict(
            identity, Direction='inbound', CallStatus='in-progress')))
        action = ElementTree.fromstring(response.content).find('AIGather').get('action')
        result = json.dumps({'status': 'valid', 'result': {'order': '0047'}}).encode()
        data = dict(identity, Status='valid', Base64Result=base64.b64encode(result).decode(),
                    Base64MessageHistory=base64.b64encode(b'private conversation').decode())
        return urlsplit(action).path, data, self.env['connect.call']._telnyx_call_for_sid(sid)

    def test_gather_identity_conflict_does_not_consume_the_prompt(self):
        action, data, call = self._signed_gather('signed-gather-origin')
        initial = call.telnyx_flow_cursor
        self.assertNotIn(data['From'], str(initial))
        for field in ('From', 'To', 'Caller', 'Called', 'ParentCallSid', 'AccountSid', 'ConnectionId'):
            response = self._post_body(action, urlencode(dict(data, **{field: '+12025550199'})))
            self.assertIn('<Hangup', response.text, field)
        for field in ('CallSid', 'From', 'ConnectionId'):
            response = self._post_body(action, urlencode(data) + '&' + field + '=other')
            self.assertIn('<Hangup', response.text, field)
        compat.invalidate_recordset(call)
        self.assertFalse(call.telnyx_gather_data)
        self.assertEqual(call.telnyx_flow_cursor, initial)
        self.assertIn('Workshop', self._post_body(action, urlencode(data)).text)
        self.assertIn('<Hangup', self._post_body(action, urlencode(data)).text)
        compat.invalidate_recordset(call)
        self.assertEqual(call.telnyx_gather_data, {'intake': {'order': '0047'}})
        for field in ('Base64Result', 'Base64MessageHistory'):
            self.assertNotIn(data[field], format_telnyx_debug_payload({'form': data}))

    def test_gather_after_an_unanswered_employee_accepts_the_answers(self):
        action, data, call = self._signed_gather('signed-gather-fallback')
        call.write({'telnyx_flow_version': False, 'telnyx_flow_cursor': False})
        exten = self.env['connect.telnyx.exten'].create({
            'number': '8461', 'dst': f'connect.telnyx.callflow,{self.callflow.id}'})
        self.connect_user.write({'telnyx_no_answer_action': 'extension', 'telnyx_no_answer_exten': exten.id})
        identity = {key: data[key] for key in ('CallSid', 'From', 'To', 'AccountSid', 'ConnectionId')}
        # Telnyx reports the unanswered phone as To, only in the Dial action.
        response = self._post_body(f'/telnyx/webhook/connect.user/call_action/{self.connect_user.id}', urlencode(dict(
            identity, To='sip:gencred-phone@sip.telnyx.com', Direction='inbound', CallStatus='in-progress',
            DialCallStatus='no-answer', DialCallSid='v3:unanswered')))
        action = urlsplit(ElementTree.fromstring(response.content).find('AIGather').get('action')).path
        wrong = self._post_body(action, urlencode(dict(data, From='+12025550199')))
        self.assertIn('<Hangup', wrong.text)
        self.assertIn('Workshop', self._post_body(action, urlencode(data)).text)
        compat.invalidate_recordset(call)
        self.assertEqual(call.telnyx_gather_data, {'intake': {'order': '0047'}})

    def _incomplete_gather(self, extra):
        action, data, call = self._signed_gather('signed-gather-incomplete')
        self.assertIn('Reception', self._post_body(action, urlencode(data) + extra).text)
        compat.invalidate_recordset(call)
        self.assertFalse(call.telnyx_gather_data)
        self.assertIn('<Hangup', self._post_body(action, urlencode(data)).text)

    def test_repeated_gather_status(self):
        self._incomplete_gather('&Status=invalid')

    def test_repeated_gather_result(self):
        self._incomplete_gather('&Base64Result=other')

    def test_signed_number_webhook_routes_after_hours_and_logs_call(self):
        calendar = self.env['resource.calendar'].create({
            'name': 'No office hours', 'tz': 'UTC', 'attendance_ids': [(5, 0, 0)],
        })
        schedule = self.env['connect.schedule'].create({
            'name': 'Closed', 'calendar_id': calendar.id,
        })
        number = self.env['connect.telnyx.number'].create({
            'phone_number': '+12025550183', 'schedule_id': schedule.id,
            'destination': 'callflow', 'callflow': self.callflow.id,
            'closed_message': 'Sales & support are closed.',
        })
        app = self.env.ref('connect_telnyx.number_route_call')
        sid = 'signed-closed-number'
        response = self._post_body(
            f'/telnyx/webhook/texml/{app.id}',
            urlencode({'To': number.phone_number, 'From': '+12025550184',
                       'Direction': 'inbound', 'CallSid': sid, 'CallStatus': 'initiated'}))
        self.assertEqual(response.status_code, 200)
        xml = ElementTree.fromstring(response.content)
        self.assertEqual([node.tag for node in xml], ['Say', 'Hangup'])
        self.assertEqual(xml.findtext('Say'), number.closed_message)
        self.assertTrue(xml.find('Say').get('voice'))
        call = self.env['connect.call']._telnyx_call_for_sid(sid)
        self.assertEqual(call.direction, 'incoming')
        self.assertEqual(call.called, number.phone_number)
        self.assertEqual(call.telnyx_hours_state, 'closed')
        self.assertEqual(call.telnyx_hours_point, 'number')
        self.assertTrue(call.telnyx_hours_at)
        self.assertFalse(call.telnyx_route_reason)

    def test_signed_inbound_application_after_directionless_completion(self):
        # Both endpoints of the test call belong to the same account. Only
        # the inbound channel has an application request, delayed by 32s.
        company = self.env.company
        number = self.env['connect.telnyx.number'].create({
            'phone_number': '+12025550183', 'routing_company_id': company.id,
            'destination': 'callflow', 'callflow': self.callflow.id})
        caller = self.env['res.partner'].create({
            'name': 'Late inbound caller', 'phone': '+12025550184', 'company_id': company.id})
        status = {'To': number.phone_number, 'From': caller.phone, 'CallSid': 'v3:late-did',
                  'CallStatus': 'completed', 'CallDuration': '4'}
        app = self.env.ref('connect_telnyx.number_route_call')
        route = f'/telnyx/webhook/texml/{app.id}'
        calls = self.env['connect.call']

        def find(sid):
            self.env.cache.invalidate()
            return calls._telnyx_call_for_sid(sid)

        with patch.object(type(calls), 'register_call') as register:
            for sid in (status['CallSid'], 'v3:outbound-control'):
                self._post_body('/telnyx/webhook/callstatus', urlencode(dict(status, CallSid=sid)))
            call = find(status['CallSid'])
            self.assertEqual(call.channels.telnyx_pending_company_id, company)
            self.assertFalse(call.routing_company_id or call.partner)
            self.assertEqual(call.direction, 'outgoing')
            self.assertTrue(call.handled_call)
            self.assertEqual(call.duration, 4)
            # A reassignment in between deliveries must not reassign the call.
            number.routing_company_id = False
            incoming = dict(status, Direction='inbound', CallStatus='in-progress', CallDuration='0')
            for changed in ({'From': '+12025550189'}, {'ParentCallSid': 'wrong-root'},
                            {'Direction': 'outbound-api'}, {'To': '+12025550181'}):
                result = self._post_body(route, urlencode(dict(incoming, **changed)))
                self.assertEqual([e.tag for e in ElementTree.fromstring(result.content)], ['Hangup'])
            self._post_body(route, urlencode(incoming), sign=False)
            self.assertFalse(find(status['CallSid']).routing_company_id)
            register.assert_not_called()
            for _ in range(2):
                result = self._post_body(route, urlencode(incoming))
                self.assertEqual([e.tag for e in ElementTree.fromstring(result.content)], ['Hangup'])
            register.assert_called_once()
            self.assertEqual(find(status['CallSid']), call)
            self.assertEqual(call.direction, 'incoming')
            self.assertEqual(call.channels.technical_direction, 'inbound')
            self.assertEqual(call.telnyx_delivery_state, 'late')
            self.assertFalse(call.channels.telnyx_pending_company_id)
            self.assertEqual(call.routing_company_id, company)
            self.assertEqual(call.company_id, company)
            self.assertEqual(call.channels.company_id, company)
            self.assertEqual(call.partner, caller)
            self.assertEqual(call.channels.partner, caller)
            self.assertEqual(call.status, 'completed')
            self.assertEqual(call.duration, 4)
            self.assertFalse(call.handled_call or call.telnyx_route_reason or call.telnyx_attempt_ids)
            control = find('v3:outbound-control')
            self.assertEqual(control.direction, 'outgoing')
            self.assertFalse(control.routing_company_id or control.partner)
            self.assertTrue(control.handled_call)

    def test_signed_direct_dial_uses_only_its_own_attempt(self):
        self.connect_user.telnyx_busy_action = 'voicemail'
        call = self.env['connect.call'].create({
            'caller': '+12025550183', 'called': '+12025550184',
            'status': 'in-progress', 'direction': 'incoming',
        })
        channel = self.env['connect.channel'].create({
            'sid': 'signed-parent', 'call': call.id, 'caller': call.caller,
            'called': call.called, 'technical_direction': 'inbound',
        })
        device = self.env['connect.telnyx.user_callflow'].create({
            'user': self.connect_user.id, 'callflow_type': 'client', 'method': '_telnyx_render_client',
        })
        attempt = self.env['connect.telnyx.user_callflow_call'].create({
            'call': call.id, 'callflow': device.id,
        })
        path = f'/telnyx/webhook/connect.user/call_action/{self.connect_user.id}'
        body = urlencode({'CallSid': channel.sid, 'CallStatus': 'in-progress', 'DialCallStatus': 'busy'})
        for key, tag in [(attempt.id + 1, 'Hangup'), (attempt.id, 'Record'), (attempt.id, 'Record')]:
            response = self._post_body(f'{path}?attempt_id={key}', body)
            self.assertEqual(response.status_code, 200)
            self.assertIsNotNone(ElementTree.fromstring(response.content).find(tag))

    def test_signed_inbound_queue_requires_the_choice_in_the_verified_form(self):
        agent = self.connect_user
        queue = self.env['connect.telnyx.queue'].create({
            'name': 'Signed callback queue', 'direct_agents': [(4, agent.id)],
            'callback_employee': agent.id, 'paused': [(4, agent.id)]})
        number = self.env['connect.telnyx.number'].create({
            'phone_number': '+12025550054', 'destination': 'queue', 'queue': queue.id,
            'routing_company_id': self.env.company.id})
        path = f'/telnyx/webhook/connect.telnyx.queue/call_action/{queue.id}?step=0'
        for i, choice in enumerate(['', '1']):
            sid = 'signed-queue-opt-%d' % i
            start = self._post_body('/telnyx/webhook/number', urlencode({
                'To': number.phone_number, 'From': '+12025550055', 'Direction': 'inbound',
                'CallSid': sid, 'CallStatus': 'initiated'}))
            gather = ElementTree.fromstring(start.content).find('Gather')
            self.assertIsNotNone(gather, start.text)
            self.assertTrue(gather.get('action').endswith(path))
            body = urlencode({'CallSid': sid, 'CallStatus': 'in-progress', 'Digits': choice})
            req = self.env['connect.telnyx.callback']
            call = self.env['connect.call']._telnyx_call_for_sid(sid)
            domain = [('source_call_id', '=', call.id)]
            self._post_body(path, body, sign=False)
            self.assertFalse(req.search(domain))
            for attempt in range(2):
                result = self._post_body(path + '&Digits=1&From=%2B12025550056', body)
                self.assertEqual(result.status_code, 200)
                self.assertEqual(req.search_count(domain), i)
            compat.invalidate_recordset(call)
            self.assertEqual(call.telnyx_queue_state, 'callback' if choice else 'waiting')
            if choice:
                self.assertEqual(req.search(domain).phone, '+12025550055')

    def test_queue_action_uses_signed_dial_result_and_url_step(self):
        queue = self.env['connect.telnyx.queue'].create({
            'name': 'Signed offer', 'direct_agents': [(4, self.connect_user.id)]})
        call = self.env['connect.call'].create({'status': 'in-progress', 'telnyx_logged': True})
        parent = self.env['connect.channel'].create({
            'call': call.id, 'sid': 'signed-queue-parent', 'status': 'in-progress'})
        call.write({'telnyx_queue_id': queue.id, 'telnyx_queue_state': 'ringing',
                    'telnyx_queue_start': call.create_date, 'telnyx_queue_deadline': call.create_date,
                    'telnyx_queue_step': {'parent': parent.id, 'agents': [self.connect_user.id], 'index': 3}})
        url = f'/telnyx/webhook/connect.telnyx.queue/call_action/{queue.id}?step=3'
        body = urlencode({'CallSid': parent.sid, 'CallStatus': 'completed', 'DialCallStatus': 'completed',
                          'DialCallSid': 'signed-offer-leg'})
        result = self._post_body(url, body)
        self.assertEqual(result.status_code, 200)
        self.assertIsNotNone(ElementTree.fromstring(result.content).find('Hangup'))
        compat.invalidate_recordset(call)
        self.assertEqual(call.telnyx_queue_state, 'answered')
        self.assertEqual(call.telnyx_queue_step['answer_sid'], 'signed-offer-leg')
        self.assertTrue(call.handled_call)

    def test_signed_complex_form_uses_original_raw_body(self):
        parts = [
            'AccountSid=0c1d2e3f-4a5b-678c-9d0e-1f2a3b4c5d6e',
            'ApiVersion=2010-04-01',
            'CallSid=v3%3Aparent-leg-0123456789abcdef',
            'DialCallSid=v3%3Asip-leg-fedcba9876543210',
            'CallStatus=completed',
            'DialCallStatus=completed',
            'DialCallDuration=9',
            'DialSipResponseCode=200',
            'Direction=inbound',
            'From=%2B15551230000',
            'To=sip%3A101%40example.sip.telnyx.com',
            'CallerName=External+Caller',
            'SipHeader_X-Telnyx-Disconnect-Reason=normal%20clearing',
            (
                'RecordingUrl=https%3A%2F%2Fexample.test%2Frecordings%2F'
                'call.mp3%3FX-Amz-Algorithm%3DAWS4-HMAC-SHA256'
                '%26X-Amz-Credential%3Dtest%252F20260816%252Fus-east-1'
                '%252Fs3%252Faws4_request%26X-Amz-Signature%3D' +
                'a' * 1400
            ),
        ]
        body = '&'.join(parts)
        self.assertEqual(len(body.encode()), 1998)
        response = self._post_body(
            '/telnyx/webhook/texml/{}'.format(self.texml.id),
            body,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn('<Reject', response.text)
        self.assertNotIn('Invalid Telnyx request', response.text)

    def test_invalid_call_action_signatures_hang_up_silently(self):
        paths = [
            '/telnyx/webhook/connect.user/call_action/{}'.format(
                self.connect_user.id),
            '/telnyx/webhook/callaction',
            '/telnyx/webhook/transfer/123',
            f'/telnyx/webhook/callflow/{self.callflow.id}/salesperson_action',
        ]
        for path in paths:
            with self.subTest(path=path):
                response = self._post_body(
                    path, 'CallStatus=completed', sign=False)
                self.assertEqual(response.status_code, 200)
                self.assertIn('<Hangup', response.text)
                self.assertNotIn('<Say', response.text)
                self.assertNotIn('Invalid Telnyx request', response.text)

    def test_signed_salesperson_dial_failure_returns_the_prompt(self):
        response = self._post_body(
            f'/telnyx/webhook/callflow/{self.callflow.id}/salesperson_action',
            urlencode({'CallStatus': 'in-progress', 'DialCallStatus': 'no-answer', 'From': '+12025550117'}),
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(self.callflow.prompt_message, response.text)

    def test_signed_salesperson_dial_failure_after_caller_hangup_only_hangs_up(self):
        response = self._post_body(
            f'/telnyx/webhook/callflow/{self.callflow.id}/salesperson_action',
            urlencode({'CallStatus': 'completed', 'DialCallStatus': 'no-answer', 'From': '+12025550117'}),
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn('<Hangup', response.text)
        for verb in ('Say', 'Gather', 'Dial', 'Record'):
            with self.subTest(verb=verb):
                self.assertNotIn(f'<{verb}', response.text)

    def test_signed_personal_assistant_variables_greet_and_disable_transfer(self):
        assistant = self.env['connect.telnyx.ai_assistant'].with_context(
            skip_telnyx_ai_sync=True).create({
                'name': 'Signed personal assistant', 'sid': 'signed-personal',
                'manager': self.connect_user.id, 'record_calls': True,
            })
        partner = self.env['res.partner'].create({
            'name': 'Known caller', 'phone': '+12025550138',
        })
        call = self.env['connect.call'].create({
            'caller': partner.phone, 'called': '+12025550139',
            'direction': 'incoming', 'status': 'in-progress',
            'telnyx_ai_assistant': assistant.id,
            'telnyx_ai_fallback_user': self.connect_user.id,
            'telnyx_ai_fallback_company': self.connect_user.user.company_id.id,
        })
        self.env['connect.channel'].create({
            'sid': 'signed-personal-call', 'call': call.id,
        })
        response = self._post_body(
            f'/telnyx/webhook/assistant/{assistant.id}/variables',
            json.dumps({'data': {'payload': {
                'assistant_id': assistant.sid,
                'call_control_id': 'signed-personal-call',
                'telnyx_conversation_id': 'signed-personal-conversation',
                'telnyx_end_user_target': partner.phone,
            }}}), content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        variables = response.json()['dynamic_variables']
        greeting = variables['odoo_initial_greeting']
        self.assertIn(partner.name, greeting)
        self.assertIn(self.connect_user.name, greeting)
        self.assertIn('personal AI assistant', greeting)
        self.assertIn('What are you calling about', greeting)
        self.assertTrue(variables['personal_assistant_fallback'])
        self.assertFalse(variables['transfer_available'])
        self.assertEqual(call.partner, partner)
        self.assertEqual(call.telnyx_ai_conversation_id, 'signed-personal-conversation')

    def test_archived_assistant_variables_without_local_call(self):
        assistant = self.env['connect.telnyx.ai_assistant'].with_context(skip_telnyx_ai_sync=True).create({
            'name': 'Former receptionist', 'sid': 'former-receptionist', 'memory_enabled': True})
        path = f'/telnyx/webhook/assistant/{assistant.id}/variables'
        body = json.dumps({'data': {'payload': {
            'assistant_id': assistant.sid, 'call_control_id': 'former-call',
            'telnyx_conversation_id': 'former-conversation', 'telnyx_end_user_target': '+12025550129',
        }}})
        response = self._post_body(path, body, content_type='application/json')
        self.assertEqual(response.status_code, 200)
        self.assertIn('dynamic_variables', response.json())
        assistant.active = False
        with patch.object(type(assistant), '_strict_partner_match') as lookup:
            response = self._post_body(path, body, content_type='application/json')
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json(), {'error': 'assistant_not_found'})
            lookup.assert_not_called()

    def test_assistant_variables_do_not_mix_company_contact_or_phone_history(self):
        assistants = self.env['connect.telnyx.ai_assistant'].with_context(skip_telnyx_ai_sync=True)
        assistant = assistants.create({'name': 'Office', 'sid': 'office-ai', 'memory_enabled': True})
        another = assistants.create({'name': 'Other', 'sid': 'other-ai'})
        foreign = self.env['res.company'].create({'name': 'Isolated'})
        contact = self.env['res.partner'].create({
            'name': 'Isolated customer', 'phone': '+12025555086', 'company_id': foreign.id})
        call = self.env['connect.call'].create({
            'caller': contact.phone, 'direction': 'incoming', 'status': 'in-progress',
            'telnyx_ai_assistant': assistant.id, 'routing_company_id': self.env.company.id})
        self.env['connect.channel'].create({'sid': 'office-ai-call', 'call': call.id})
        for actor, code in ((another, 403), (assistant, 200)):
            response = self._post_body(
                f'/telnyx/webhook/assistant/{actor.id}/variables',
                json.dumps({'data': {'payload': {
                    'assistant_id': actor.sid, 'call_control_id': 'office-ai-call',
                    'telnyx_conversation_id': 'office-conversation',
                    'telnyx_end_user_target': contact.phone}}}), content_type='application/json')
            self.assertEqual(response.status_code, code)
            self.assertNotIn(contact.name, response.text)
        result = response.json()
        self.assertNotIn('memory', result)
        self.assertFalse(result['dynamic_variables']['found'])
        self.assertFalse(result['conversation']['metadata']['odoo_partner_id'])
        self.assertFalse(call.partner)
        self.assertEqual(call.telnyx_ai_assistant, assistant)

    def test_shared_assistant_uses_only_the_verified_recipient(self):
        manager = self.env['connect.user'].with_context(
            no_clear_cache=True, no_telnyx_create=True).create({
                'user': new_test_user(self.env, login='shared_direct_manager').id,
            })
        assistant = self.env['connect.telnyx.ai_assistant'].create({
            'name': 'Shared', 'sid': 'signed-shared', 'manager': manager.id,
            'record_calls': True, 'memory_enabled': True, 'share_for_unanswered_calls': True,
            'check_registration_before_transfer': False,
        })
        call = self.env['connect.call'].create({
            'caller': '+12025550136', 'called': '+12025550139',
            'direction': 'incoming', 'status': 'in-progress',
            'telnyx_ai_assistant': assistant.id,
            'telnyx_ai_fallback_user': self.connect_user.id,
            'telnyx_ai_fallback_company': self.connect_user.user.company_id.id,
        })
        self.env['connect.channel'].create({'sid': 'shared-call', 'call': call.id})

        def variables(sid, conversation):
            response = self._post_body(
                f'/telnyx/webhook/assistant/{assistant.id}/variables',
                json.dumps({'payload': {
                    'assistant_id': assistant.sid, 'call_control_id': sid,
                    'telnyx_conversation_id': conversation, 'telnyx_end_user_target': call.caller,
                }}), content_type='application/json',
            )
            self.assertEqual(response.status_code, 200)
            self.assertNotIn('memory', response.json())
            return response.json()['dynamic_variables']

        greeting = variables('shared-call', 'shared-conversation')
        self.assertIn(self.connect_user.name, greeting['odoo_initial_greeting'])
        self.assertNotIn(manager.name, greeting['odoo_initial_greeting'])
        self.assertFalse(greeting['transfer_targets'])
        for sid in ['missing-call', 'shared-call']:
            rejected = variables(sid, 'different-conversation')
            self.assertNotIn(manager.name, rejected['odoo_initial_greeting'])
            self.assertNotIn(self.connect_user.name, rejected['odoo_initial_greeting'])
            self.assertFalse(rejected['transfer_targets'])
        self.assertEqual(call.telnyx_ai_conversation_id, 'shared-conversation')

    def test_direct_manager_and_private_memory_scope(self):
        assistant = self.env['connect.telnyx.ai_assistant'].create({
            'name': 'Direct', 'sid': 'signed-direct', 'manager': self.connect_user.id,
            'record_calls': True, 'memory_enabled': True, 'share_for_unanswered_calls': True,
            'check_registration_before_transfer': False,
        })
        call = self.env['connect.call'].create({
            'caller': '+12025550131', 'called': '+12025550139',
            'direction': 'incoming', 'status': 'in-progress',
        })
        self.env['connect.channel'].create({'sid': 'direct-call', 'call': call.id})
        body = json.dumps({'payload': {
            'assistant_id': assistant.sid, 'call_control_id': 'direct-call',
            'telnyx_conversation_id': 'direct-conversation', 'telnyx_end_user_target': call.caller,
        }})
        path = f'/telnyx/webhook/assistant/{assistant.id}/variables'
        shared = self._post_body(path, body, content_type='application/json').json()
        self.assertNotIn('memory', shared)
        self.assertNotIn('odoo_memory_assistant', shared['conversation']['metadata'])
        self.assertFalse(shared['dynamic_variables']['personal_assistant_fallback'])
        self.assertIn(self.connect_user.name, shared['dynamic_variables']['unavailable_transfer_targets'])
        assistant.share_for_unanswered_calls = False
        private = self._post_body(path, body, content_type='application/json').json()
        self.assertEqual(private['conversation']['metadata']['odoo_memory_assistant'], str(assistant.id))
        self.assertIn(f'metadata->odoo_memory_assistant=eq.{assistant.id}&',
                      private['memory']['conversation_query'])

    def _live_tool(self, *, scoped=True):
        agent = self.env['connect.telnyx.ai_assistant'].with_context(skip_telnyx_ai_sync=True).create({
            'name': 'Tool fixture', 'sid': 'tool-http-test', 'enable_contact_tools': True,
            'callback_employee': self.connect_user.id})
        # A populated upgrade database can already contain our example caller.
        phones = ('+120255501%02d' % suffix for suffix in range(29, 100))
        company = self.env.company if scoped else self.env['res.company']
        caller = next(phone for phone in phones if not agent._strict_partner_match(phone, company)[1])
        call = self.env['connect.call'].create({
            'caller': caller, 'called': '+12025550119', 'direction': 'incoming',
            'status': 'in-progress', 'routing_company_id': company.id,
            'telnyx_ai_assistant': agent.id})
        leg = self.env['connect.channel'].create({
            'call': call.id, 'sid': 'voice-tools-qa', 'caller': call.caller, 'status': 'in-progress'})
        return agent, leg

    def test_conversation_events_do_not_replace_the_phone_leg(self):
        agent, leg = self._live_tool()
        call = leg.call
        leg.duration = 17
        call.telnyx_call_sid = leg.sid
        path = f'/telnyx/webhook/assistant/{agent.id}/tool/lookup_contact'
        headers = {'x-telnyx-call-control-id': leg.sid, 'X-Odoo-Telnyx-Token': agent.tool_token}

        def event(name, **changes):
            params = dict(CallSid=leg.sid, CallStatus=name, ConversationId='voice-qa', DurationSec='1')
            if name == 'conversation_ended':
                # Telnyx always adds the dialogue to this event.
                params['Messages'] = json.dumps([{'role': 'assistant', 'content': 'Hello'}])
            response = self._post_body('/telnyx/webhook/callstatus', urlencode(dict(params, **changes)))
            self.assertEqual(response.status_code, 200)
            self.env.cache.invalidate()
            self.assertEqual(leg.status, 'in-progress')
            self.assertEqual(call.status, 'in-progress')
            self.assertEqual(leg.duration, 17)

        def lookup():
            return self._post_body(path, '{}', content_type='application/json', extra=headers)

        event('conversation_created')
        self.assertEqual(call.telnyx_ai_conversation_id, 'voice-qa')
        event('conversation_ended', ConversationId='other', Reason='greeting_error')
        self.assertFalse(call.has_error)
        self.assertFalse(call.sudo().telnyx_ai_ended_at)
        self.assertEqual(lookup().status_code, 200)
        event('conversation_ended', Reason='user_hangup')
        closed = call.sudo().telnyx_ai_ended_at
        self.assertTrue(closed)
        event('conversation_ended', Reason='greeting_error')
        event('conversation_created')
        self.assertFalse(call.has_error)
        self.assertEqual(call.sudo().telnyx_ai_ended_at, closed)
        self.assertEqual(lookup().json()['error'], 'voice_call_required')
        # A message update that uses the call status address stays ignored.
        call.telnyx_ai_conversation_id = False
        event('in-progress', ConversationId='messages-only', Messages='[]')
        self.assertFalse(call.telnyx_ai_conversation_id)

    def test_failed_conversation_with_dialogue_reaches_the_call(self):
        _agent, leg = self._live_tool()
        leg.call.write({'telnyx_call_sid': leg.sid, 'telnyx_ai_conversation_id': 'voice-qa'})
        self._post_body('/telnyx/webhook/callstatus', urlencode({
            'CallSid': leg.sid, 'CallStatus': 'conversation_ended', 'ConversationId': 'voice-qa',
            'Reason': 'greeting_error', 'DurationSec': '0', 'Messages': '[]', 'TransferStatus': ''}))
        self.env['base'].flush()
        self.env.cache.invalidate()
        self.assertEqual(leg.call.error_code, 'greeting_error')
        self.assertTrue(leg.call.sudo().telnyx_ai_ended_at)

    def test_keypad_decision_requires_signed_form_and_unique_digit(self):
        _agent, leg = self._live_tool()
        call = leg.call
        url = f'/telnyx/webhook/keypad/{call.id}/decision'
        body = urlencode({'CallSid': 'v3:private', 'AccountSid': 'lab', 'Digits': '1'})
        with patch.object(type(call), '_on_keypad_event', autospec=True,
                          return_value='<Response><Pause/></Response>') as received:
            self.assertIn('Hangup', self._post_body(url, body, sign=False).text)
            self.assertIn('Hangup', self._post_body(url + '?Digits=1', body).text)
            self.assertIn('Hangup', self._post_body(url, body + '&Digits=2').text)
            self.assertIn('Hangup', self._post_body(url, '{}', content_type='application/json').text)
            received.assert_not_called()
            self.assertIn('Pause', self._post_body(url, body).text)
            received.assert_called_once()
            row, stage, form = received.call_args.args
            self.assertEqual(row.id, call.id)
            self.assertEqual(row.env.uid, self.env.ref('connect.user_connect_webhook').id)
            self.assertEqual((stage, form.get('Digits')), ('decision', '1'))
            self.env['connect.settings'].sudo().set_param('telnyx_verify_requests', False)
            self.assertIn('Hangup', self._post_body(url, body).text)
            received.assert_called_once()

    def test_tool_needs_signature_token_live_leg_and_same_party(self):
        agent, leg = self._live_tool()
        party, other = self.env['res.partner'].create([
            {'name': name, 'phone': phone, 'company_id': self.env.company.id}
            for name, phone in [('Customer', leg.caller), ('Different person', '+12025550128')]])
        path = f'/telnyx/webhook/assistant/{agent.id}/tool/add_contact_note'
        headers = {'X-Odoo-Telnyx-Token': agent.tool_token, 'x-telnyx-call-control-id': leg.sid}
        data = {'note': 'Confirmed spare part dimensions'}

        def submit(values=data, sign=True, **changes):
            return self._post_body(path, json.dumps(values), sign=sign, content_type='application/json',
                                   extra={**headers, **changes})

        self.assertEqual(submit(sign=False).json()['error'], 'invalid_signature')
        self.assertEqual(submit(**{'X-Odoo-Telnyx-Token': 'wrong'}).json()['error'], 'unauthorized')
        self.assertEqual(submit(**{'x-telnyx-call-control-id': 'missing'}).json()['error'], 'voice_call_required')
        self.assertEqual(submit(dict(data, phone=other.phone)).json()['error'], 'caller_mismatch')
        self.assertFalse(leg.call.telnyx_ai_note_keys)
        duplicate = self.env['res.partner'].create({
            'name': 'Ambiguous customer', 'phone': party.phone, 'company_id': self.env.company.id})
        self.assertEqual(submit().json()['error'], 'contact_not_found')
        self.assertFalse((party | duplicate).mapped('message_ids').filtered(lambda m: data['note'] in (m.body or '')))
        duplicate.active = False
        self.assertTrue(submit().json()['ok'])
        self.assertTrue(submit(dict(data, phone=party.phone)).json()['ok'])
        self.assertTrue(submit({'note': 'Correction to dimensions'}).json()['ok'])
        self.env.cache.invalidate()
        self.assertEqual(len(party.message_ids.filtered(lambda m: data['note'] in (m.body or ''))), 1)
        self.assertFalse(other.message_ids.filtered(lambda m: data['note'] in (m.body or '')))
        self.assertEqual(len(leg.call.telnyx_ai_note_keys), 2)
        self.assertNotIn('dimensions', str(leg.call.telnyx_ai_note_keys))
        leg.call.telnyx_ai_assistant = False
        self.assertEqual(submit().json()['error'], 'voice_call_required')
        leg.call.telnyx_ai_assistant = agent
        leg.status = 'completed'
        self.assertEqual(submit().json()['error'], 'voice_call_required')

    def test_voice_retries_after_contact_number_reassignment(self):
        agent, leg = self._live_tool(scoped=False)
        agent.memory_enabled = True
        original = self.env['res.partner'].create({'name': 'Original caller', 'phone': leg.caller})
        base = f'/telnyx/webhook/assistant/{agent.id}'
        headers = {'X-Odoo-Telnyx-Token': agent.tool_token, 'x-telnyx-call-control-id': leg.sid}
        event = {'payload': {'assistant_id': agent.sid, 'call_control_id': leg.sid,
                             'telnyx_conversation_id': 'contact-retry', 'telnyx_end_user_target': leg.caller}}
        note = {'note': 'Confirmed private order details'}

        def post(path, data):
            response = self._post_body(base + path, json.dumps(data), content_type='application/json', extra=headers)
            self.assertEqual(response.status_code, 200)
            return response.json()

        first = post('/variables', event)
        self.assertIn('memory', first)
        self.assertEqual(first['dynamic_variables']['partner_id'], original.id)
        self.assertEqual(post('/tool/lookup_contact', {})['partner_id'], original.id)
        self.assertEqual(post('/tool/add_contact_note', note)['partner_id'], original.id)
        original.phone = False
        replacement = self.env['res.partner'].create({
            'name': 'Replacement customer', 'phone': leg.caller, 'email': 'replacement@example.test'})
        self.assertEqual(agent._strict_partner_match(leg.caller)[0], replacement)
        retry = post('/variables', event)
        self.assertNotIn('memory', retry)
        self.assertNotIn('odoo_memory_assistant', retry['conversation']['metadata'])
        self.assertFalse(retry['conversation']['metadata']['odoo_partner_id'])
        for values in (retry['dynamic_variables'], post('/tool/lookup_contact', {})):
            self.assertFalse(values['found'])
            self.assertNotIn('partner_id', values)
            self.assertNotIn(replacement.name, str(values))
            self.assertNotIn(replacement.email, str(values))
        self.assertEqual(post('/tool/add_contact_note', note), {'ok': False, 'error': 'contact_not_found'})
        self.env.cache.invalidate()
        self.assertEqual(leg.call.partner, original)
        self.assertEqual(len(original.message_ids.filtered(lambda m: note['note'] in (m.body or ''))), 1)
        self.assertFalse(replacement.message_ids.filtered(lambda m: note['note'] in (m.body or '')))

    def test_confirmed_callback_retry_returns_the_existing_request(self):
        agent, leg = self._live_tool()
        path = f'/telnyx/webhook/assistant/{agent.id}/tool/register_call_request'
        headers = {'X-Odoo-Telnyx-Token': agent.tool_token, 'x-telnyx-call-control-id': leg.sid}
        body = json.dumps({'title': 'Call about bikes', 'summary': 'Pricing', 'phone': '+12025550134',
                           'callback_requested': True})
        for _ in range(2):
            result = self._post_body(path, body, content_type='application/json', extra=headers)
            self.assertTrue(result.json().get('callback_assigned'), result.text)
        self.env.cache.invalidate()
        callbacks = self.env['connect.telnyx.callback'].search([('source_call_id', '=', leg.call.id)])
        self.assertEqual(callbacks.ensure_one().phone, leg.caller)
        self.assertEqual(len(callbacks.activity_ids), 1)
        actor = self.env.ref('connect.user_connect_webhook')
        self.assertEqual(callbacks.create_uid, actor)
        note = leg.call.message_ids.filtered(lambda m: 'Call about bikes' in (m.body or ''))
        self.assertEqual(note.ensure_one().author_id, actor.partner_id)

    def test_tool_failure_rolls_back_without_speaking_or_logging_internal_details(self):
        agent, leg = self._live_tool()
        private = 'private label for rollback test'
        path = f'/telnyx/webhook/assistant/{agent.id}/tool/lookup_contact'
        headers = {'x-telnyx-call-control-id': leg.sid, 'X-Odoo-Telnyx-Token': agent.tool_token}
        for kind, code in ((RuntimeError, 'tool_unavailable'), (ValidationError, 'invalid_tool_request')):
            def failing(record, *args, **kwargs):
                record.env['res.partner'].create({'name': private})
                raise kind(private)

            with patch.object(type(agent), '_execute_tool', failing), self.assertLogs(
                    'odoo.addons.connect_telnyx.controllers.telnyx_webhooks', level='WARNING') as logs:
                response = self._post_body(path, '{}', content_type='application/json', extra=headers)
            self.env.cache.invalidate()
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json(), {'ok': False, 'error': code})
            self.assertNotIn(private, str(logs.output))
            self.assertFalse(self.env['res.partner'].search_count([('name', '=', private)]))

    def test_messaging_does_not_inherit_voice_contact_or_tool_authority(self):
        agent = self.env['connect.telnyx.ai_assistant'].with_context(skip_telnyx_ai_sync=True).create({
            'name': 'Customer messaging', 'sid': 'msg-agent', 'memory_enabled': True,
            'manager': self.connect_user.id,
        })
        sender = self.env['connect.telnyx.whatsapp_sender'].create({'number': '+12025550172'})
        self.env['connect.telnyx.ai.messaging'].create({
            'name': 'Customer chat', 'profile_sid': 'msg-profile', 'assistant_id': agent.id,
            'whatsapp_id': sender.id,
        })
        partner = self.env['res.partner'].create({'name': 'Private caller', 'phone': '+12025550173'})
        base = f'/telnyx/webhook/assistant/{agent.id}'
        for channel in ('rcs', 'whatsapp_chat', None):
            body = json.dumps({'data': {'payload': {
                'telnyx_end_user_target': partner.phone, 'assistant_id': agent.sid,
                'telnyx_conversation_channel': channel,
            }}})
            result = self._post_body(base + '/variables', body, content_type='application/json').json()
            self.assertNotIn('memory', result)
            self.assertNotIn(partner.name, str(result))
            self.assertFalse(result['dynamic_variables']['transfer_targets'])
        reply = self._post_body(base + '/tool/lookup_contact', json.dumps({'phone': partner.phone}),
                                content_type='application/json', extra={'X-Odoo-Telnyx-Token': agent.tool_token})
        self.assertEqual(reply.status_code, 403)
        self.assertEqual(reply.json()['error'], 'voice_call_required')
        self.assertNotIn(partner.name, reply.text)

    def test_text_variables_after_profile_reassignment(self):
        assistants = self.env['connect.telnyx.ai_assistant'].with_context(skip_telnyx_ai_sync=True)
        former = assistants.create({'name': 'Former agent', 'sid': 'former-chat', 'memory_enabled': True})
        replacement = assistants.create({'name': 'New agent', 'sid': 'new-chat'})
        sender = self.env['connect.telnyx.whatsapp_sender'].create({'number': '+12025550172'})
        profile = self.env['connect.telnyx.ai.messaging'].create({
            'name': 'Support', 'profile_sid': 'chat-support', 'assistant_id': former.id,
            'whatsapp_id': sender.id,
        })
        path = f'/telnyx/webhook/assistant/{former.id}/variables'
        body = json.dumps({'data': {'payload': {
            'assistant_id': former.sid, 'telnyx_end_user_target': '+12025550173',
            'telnyx_conversation_channel': 'whatsapp_chat',
        }}})
        profile.assistant_id = replacement
        self.assertFalse(former._messaging_profile())
        with patch.object(type(former), '_strict_partner_match', return_value=(self.env['res.partner'], 0)) as lookup:
            response = self._post_body(path, body, content_type='application/json')
            self.assertEqual(response.status_code, 200)
            lookup.assert_not_called()
        result = response.json()
        self.assertNotIn('memory', result)
        self.assertFalse(result['dynamic_variables']['found'])
        self.assertFalse(result['dynamic_variables']['transfer_targets'])

    def _direct_number_setup(self):
        settings = self.env['connect.settings'].sudo()
        self.env['ir.config_parameter'].sudo().set_param(
            'connect_telnyx.provisioning_binding', settings._telnyx_installation_key())
        settings.set_param('telnyx_private_analysis', False)
        settings.set_param('telnyx_recording_policy', 'legacy')
        app = self.env['connect.telnyx.texml'].with_context(install_mode=True).create({
            'name': 'Caption test domain', 'code_type': 'model_method',
            'model': 'connect.telnyx.domain', 'method': 'route_call'})
        domain = self.env['connect.telnyx.domain'].with_context(no_telnyx_create=True).create({
            'friendly_name': 'Caption desk', 'subdomain': 'caption-signature',
            'sid': 'connection-caption', 'application': app.id})
        self.connect_user.write({'telnyx_domain': domain.id, 'telnyx_client_enabled': True})
        self.connect_user.telnyx_client_username = 'caption-reception'
        self.number = self.env['connect.telnyx.number'].create({
            'phone_number': '+12025550073', 'destination': 'user', 'user': self.connect_user.id,
            'live_captions': True, 'routing_company_id': self.env.company.id})
        self.caption_channels = self.env['connect.channel']
        field = 'group_ids' if release.version_info[0] >= 19 else 'groups_id'
        self.connect_user.user.write({field: [(4, self.env.ref('connect.group_user').id)]})
        self.reader = self.caption_channels.with_user(self.connect_user.user)
        self.startPatcher(patch.object(type(self.connect_user), '_telnyx_device_offline', return_value=False))
        return settings

    def _browser_inbound(self, sid):
        r = self._post_body('/telnyx/webhook/number', urlencode({
            'To': self.number.phone_number, 'From': '+12025550072', 'Direction': 'inbound',
            'CallSid': sid, 'CallStatus': 'initiated'}))
        self.assertEqual(r.status_code, 200)
        return ElementTree.fromstring(r.content)

    def _caption_decide(self, sid, digit):
        prompt = self._browser_inbound(sid)
        gather = prompt.find('Gather')
        self.assertIsNotNone(gather, ElementTree.tostring(prompt))
        self.assertEqual(gather.get('action'), prompt.findtext('Redirect'))
        self.assertIsNone(prompt.find('Start'))
        path = urlsplit(gather.get('action')).path
        data = urlencode({'CallSid': sid, 'CallStatus': 'in-progress', 'Digits': digit})
        self.assertEqual(self._post_body(path, data, sign=False).status_code, 403)
        self.assertEqual(self._post_body(path, data + '&Digits=1').status_code, 400)
        result = self._post_body(path + '?Digits=1', data)
        self.assertEqual(result.status_code, 200)
        self.assertIsNotNone(ElementTree.fromstring(self._post_body(path, data).content).find('Hangup'))
        return ElementTree.fromstring(result.content)

    def _caption_connected(self, sid, address='sip:caption-reception@sip.telnyx.com'):
        xml = self._caption_decide(sid, '1')
        transcribe = xml.find('Start/Transcription')
        self.assertIsNotNone(transcribe, ElementTree.tostring(xml))
        self.assertEqual(transcribe.get('transcriptionTracks'), 'both')
        self.assertEqual(transcribe.get('transcriptionCallbackMethod'), 'POST')
        self.assertIn('X-Connect-Captions=1', xml.findtext('Dial/Sip'))
        base = {'From': '+12025550072', 'Direction': 'inbound', 'CallStatus': 'in-progress'}
        for party in [dict(CallSid=sid, To=self.number.phone_number),
                      dict(CallSid=sid + '-rtc', ParentCallSid=sid, To=address)]:
            r = self._post_body('/telnyx/webhook/callstatus', urlencode(dict(base, **party)))
            self.assertEqual(r.status_code, 200)
        parent = self.caption_channels.search([('sid', '=', sid)])
        leg = self.caption_channels.search([('sid', '=', sid + '-rtc')])
        self.assertEqual(leg.parent_channel, parent)
        self.assertEqual(leg.called_user, self.connect_user.user)
        self.assertEqual(self.reader._telnyx_browser_leg({'channel_sid': leg.sid}), leg)
        self.assertEqual(parent._caption_recipient(self.number), leg)
        return parent, leg, urlsplit(transcribe.get('transcriptionCallback')).path, xml.find('Dial').get('action')

    def test_line_noise_filter_is_bound_to_the_number_and_does_not_replace_consent(self):
        settings = self._direct_number_setup()
        self.assertIsNone(self._browser_inbound('noise-default').find('Start'))
        self.number.write({'noise_filter': 'inbound', 'noise_engine': 'Krisp'})
        prompt = self._browser_inbound('noise-yes')
        self.assertEqual([verb.tag for verb in prompt], ['Start', 'Gather', 'Redirect'])
        self.assertEqual(prompt.find('Start/Suppression').attrib,
                         {'direction': 'inbound', 'noiseSuppressionEngine': 'Krisp'})
        choice = urlsplit(prompt.find('Gather').get('action')).path
        response = self._post_body(choice, urlencode({'CallSid': 'noise-yes', 'Digits': '1'}))
        dial = ElementTree.fromstring(response.content)
        self.assertIsNotNone(dial.find('Start/Transcription'))
        self.assertIsNone(dial.find('.//Suppression'))
        self.number.write({'live_captions': False, 'noise_filter': 'both', 'noise_engine': 'DeepFilterNet'})
        plain = self._browser_inbound('noise-direct')
        self.assertEqual([verb.tag for verb in plain], ['Start', 'Dial'])
        self.assertEqual(plain.find('Start/Suppression').get('direction'), 'both')
        self.number.action_pause_inbound()
        self.assertIsNone(self._browser_inbound('noise-paused').find('Start'))
        self.number.action_resume_inbound()
        settings.set_param('telnyx_verify_requests', False)
        self.assertIsNone(self._browser_inbound('noise-no-signatures').find('Start'))
        self.number.write({'destination': 'texml', 'texml': self.texml.id})
        self.assertEqual(self.number.noise_filter, 'off')
        with self.assertRaises(ValidationError):
            self.number.noise_filter = 'both'

    def test_conflicting_active_dids_cannot_route_or_start_captions(self):
        self._direct_number_setup()
        prompt = self._browser_inbound('did-once')
        url = urlsplit(prompt.find('Gather').get('action')).path
        # Simulate a legacy conflict that predates the active route constraint.
        with patch('odoo.addons.connect.compat.search_count', return_value=0):
            second = self.env['connect.telnyx.number'].create({
                'phone_number': self.number.phone_number, 'destination': 'callflow',
                'routing_company_id': self.env.company.id, 'callflow': self.callflow.id})
        result = self._post_body(url, urlencode({'CallSid': 'did-once', 'Digits': '1'}))
        self.assertIsNotNone(ElementTree.fromstring(result.content).find('Hangup'))
        self.assertIsNotNone(self._browser_inbound('did-twice').find('Reject'))
        leg = self.caption_channels.search([('sid', '=', 'did-twice')])
        self.assertFalse(leg.call.routing_company_id)
        second.active = False
        self.assertIsNotNone(self._browser_inbound('did-resolved').find('Gather'))

    def test_microphone_noise_preference_is_independent_and_limited_to_own_phone(self):
        self._direct_number_setup()
        phone = self.connect_user.with_user(self.connect_user.user)
        self.assertNotIn('micFilter', phone.telnyx_phone_context())
        for preference in ('on', 'off'):
            self.connect_user.telnyx_mic_filter = preference
            self.assertEqual(phone.telnyx_phone_context()['micFilter'], preference)
            self.assertEqual(self.number.noise_filter, 'off')
        with self.assertRaises(AccessError):
            phone.write({'telnyx_mic_filter': 'default'})
        with self.assertRaises(AccessError):
            self.number.with_user(self.connect_user.user).read(['noise_engine'])

    def test_captions_silence_refusal_private_policy_and_ended_parent(self):
        settings = self._direct_number_setup()
        for i, digit in enumerate(['', '2', '11']):
            xml = self._caption_decide('caption-no-%s' % i, digit)
            self.assertIsNone(xml.find('Start'))
            self.assertIsNotNone(xml.find('Dial/Sip'))
        for value in ('missing digit', '2' * 321):
            with self.assertRaises(ValidationError):
                self.number.caption_prompt = value
        settings.set_param('telnyx_private_analysis', True)
        self.assertIsNone(self._browser_inbound('caption-private').find('Gather'))
        settings.set_param('telnyx_private_analysis', False)
        settings.set_param('telnyx_recording_policy', 'off')
        self.assertIsNone(self._browser_inbound('caption-off').find('Gather'))
        self.number.write({'destination': 'callflow', 'callflow': self.callflow.id})
        self.assertFalse(self.number.live_captions)

    def test_caption_live_tracks_without_recording_or_transcription_sid(self):
        self._direct_number_setup()
        parent, leg, path, _ = self._caption_connected('live-tracks')
        body = {'CallSid': parent.sid, 'CallStatus': 'in-progress', 'IsFinal': 'true',
                'TranscriptionTrack': 'inbound', 'Confidence': '0.97', 'Transcript': ' Monday. '}
        previous = str(int(time.time()) - 2)

        def send(stamp=previous, **changes):
            response = self._post_body(path, urlencode(dict(body, **changes)), timestamp=stamp)
            self.assertEqual(response.status_code, 200)

        self.assertEqual(self._post_body(path, urlencode(body), sign=False).status_code, 403)
        self.assertEqual(self._post_body(path, urlencode(body) + '&IsFinal=false').status_code, 400)
        for changes in [{'CallSid': leg.sid}, {'CallStatus': 'completed'}, {'IsFinal': 'false'},
                        {'TranscriptionTrack': 'both'}, {'TranscriptionTrack': ''}, {'Transcript': '  '},
                        {'Transcript': 'x' * 4097}, {'TranscriptionSid': 'mixed'},
                        {'IsFinal': 'false', 'TranscriptionStatus': 'completed', 'TranscriptionSid': 'sid',
                         'TranscriptionText': 'Do not show this.'}]:
            send(**changes)
        self.assertEqual(self.reader.telnyx_live_captions(leg.sid), [])
        send()
        send()
        send(TranscriptionTrack='outbound')
        send(stamp=str(int(previous) + 1))
        self.assertEqual(self.reader.telnyx_live_captions(leg.sid), ['Monday.'] * 3)
        leg.status = 'completed'
        send(Transcript='Already disconnected.')
        self.assertFalse(self.reader.telnyx_live_captions(leg.sid))
        self.assertNotIn('lines', parent.telnyx_caption_data or {})

    def test_caption_recipient_accepts_bare_address_but_checks_user_and_host(self):
        self._direct_number_setup()
        parent, leg, path, _dial = self._caption_connected('caption-bare', 'caption-reception@sip.telnyx.com')
        body = {'CallSid': parent.sid, 'CallStatus': 'in-progress', 'TranscriptionSid': 'caption2',
                'TranscriptionStatus': 'completed', 'TranscriptionText': 'Please call back.'}
        self.assertEqual(self._post_body(path, urlencode(body)).status_code, 200)
        self.assertEqual(self.reader.telnyx_live_captions(leg.sid), ['Please call back.'])
        for address in ('other@sip.telnyx.com', 'caption-reception@example.test'):
            leg.called = address
            self.assertFalse(parent._caption_recipient(self.number))
            self.assertFalse(self.reader.telnyx_live_captions(leg.sid))

    def test_caption_signed_fragments_are_transient_and_visible_only_on_answered_leg(self):
        settings = self._direct_number_setup()
        parent, leg, path, dial = self._caption_connected('caption-yes')
        body = {'CallSid': parent.sid, 'CallStatus': 'in-progress', 'TranscriptionSid': 'caption1',
                'TranscriptionStatus': 'completed', 'TranscriptionText': 'Call me tomorrow.'}
        self.assertEqual(self.reader.telnyx_live_captions(leg.sid), [])
        self.assertEqual(self._post_body(path, urlencode(body), sign=False).status_code, 403)
        self.assertEqual(self._post_body(path, b'x' * 32769).status_code, 413)
        for changes in [{'CallSid': leg.sid}, {'TranscriptionStatus': 'partial'},
                        {'TranscriptionText': ''}, {'TranscriptionSid': 'not valid'}]:
            self.assertEqual(self._post_body(path, urlencode(dict(body, **changes))).status_code, 200)
        self.assertEqual(self.reader.telnyx_live_captions(leg.sid), [])
        for _ in range(2):
            result = self._post_body(path, urlencode(body))
            self.assertEqual(result.status_code, 200)
        self.assertEqual(self.reader.telnyx_live_captions(leg.sid), ['Call me tomorrow.'])
        self.assertFalse(self.reader.telnyx_live_captions(parent.sid))
        self.assertFalse(self.caption_channels.with_user(self.env.ref('base.user_admin')).telnyx_live_captions(leg.sid))
        with self.assertRaises(AccessError):
            parent.with_user(self.connect_user.user).read(['telnyx_caption_data'])
        leg.telnyx_forward_status = 'requested'
        self.assertFalse(self.reader.telnyx_live_captions(leg.sid))
        leg.telnyx_forward_status = False
        settings.set_param('telnyx_private_analysis', True)
        self.assertFalse(self.reader.telnyx_live_captions(leg.sid))
        settings.set_param('telnyx_private_analysis', False)
        url = urlsplit(dial)
        end = self._post_body(url.path + '?' + url.query, urlencode({
            'CallSid': parent.sid, 'DialCallSid': leg.sid, 'DialCallStatus': 'completed'}))
        self.assertIsNotNone(ElementTree.fromstring(end.content).find('Stop/Transcription'))
        compat.invalidate_recordset(parent)
        self.assertFalse(parent.telnyx_caption_data)
        self._post_body(path, urlencode(body))
        self.assertFalse(self.reader.telnyx_live_captions(leg.sid))

    def test_repeated_no_answer_stops_captions_before_forward(self):
        self._direct_number_setup()
        target = self.env['connect.user'].with_context(no_telnyx_create=True).create({
            'user': new_test_user(self.env, login='caption_forward').id,
            'telnyx_domain': self.connect_user.telnyx_domain.id,
            'telnyx_client_enabled': True, 'telnyx_client_username': 'caption-backup'})
        ext = self.env['connect.telnyx.exten'].create({'number': '8878', 'dst': f'connect.user,{target.id}'})
        self.connect_user.write({'telnyx_no_answer_action': 'extension', 'telnyx_no_answer_exten': ext.id})
        sid = 'caption-forwarding'
        xml = self._caption_decide(sid, '1')
        self.assertIsNotNone(xml.find('Start/Transcription'))
        url = urlsplit(xml.find('Dial').get('action'))
        data = urlencode({'CallSid': sid, 'CallStatus': 'in-progress', 'DialCallSid': 'missed-web',
                          'From': '+12025550072', 'To': self.number.phone_number, 'DialCallStatus': 'no-answer'})
        for _ in range(2):
            result = ElementTree.fromstring(self._post_body(url.path + '?' + url.query, data).content)
            self.assertEqual([verb.tag for verb in result], ['Stop', 'Dial'])
            self.assertIsNotNone(result.find('Stop/Transcription'))
            self.assertIn('caption-backup', result.findtext('Dial/Sip'))
        parent = self.caption_channels.search([('sid', '=', sid)])
        self.assertEqual(parent.telnyx_caption_data, {'phase': 'stopping', 'operator': self.connect_user.id})
        parent.status = 'completed'
        self.assertFalse(parent.telnyx_caption_data)

    def test_live_captions_disappear_on_hangup_or_missing_event(self):
        self._direct_number_setup()
        parent, leg, path, _ = self._caption_connected('caption-bounded')
        for i in range(14):
            self._post_body(path, urlencode({'CallSid': parent.sid, 'TranscriptionStatus': 'completed',
                'TranscriptionSid': 'frag-%d' % i, 'TranscriptionText': 'Line %d' % i}))
        self.assertEqual(self.reader.telnyx_live_captions(leg.sid), ['Line %s' % i for i in range(2, 14)])
        parent.status = 'completed'
        self.assertFalse(parent.telnyx_caption_data)
        another, other, _, _ = self._caption_connected('caption-expiry')
        another.telnyx_caption_until = fields.Datetime.now() - timedelta(seconds=2)
        self.assertFalse(self.reader.telnyx_live_captions(other.sid))
        self.caption_channels._expire_captions()
        self.assertEqual(another.telnyx_caption_data, {'phase': 'stopping', 'operator': self.connect_user.id})
        xml = another._stop_captions('<Response><Dial>1234</Dial></Response>')
        self.assertEqual([verb.tag for verb in ElementTree.fromstring(xml)], ['Stop', 'Dial'])
        self.assertFalse(another.telnyx_caption_data)

    def test_caption_policy_change_keeps_dial_and_early_leg_end_discards_speech(self):
        settings = self._direct_number_setup()
        prompt = self._browser_inbound('caption-changed')
        url = urlsplit(prompt.find('Gather').get('action'))
        settings.set_param('telnyx_private_analysis', True)
        response = self._post_body(url.path, urlencode({'CallSid': 'caption-changed', 'Digits': '1'}))
        xml = ElementTree.fromstring(response.content)
        self.assertIsNone(xml.find('Start'))
        self.assertIsNotNone(xml.find('Dial/Sip'))
        settings.set_param('telnyx_private_analysis', False)
        parent, leg, path, dial = self._caption_connected('caption-browser-closed')
        self._post_body(path, urlencode({'CallSid': parent.sid, 'TranscriptionStatus': 'completed',
                                        'TranscriptionSid': 'last', 'TranscriptionText': 'Goodbye'}))
        self.assertEqual(self.reader.telnyx_live_captions(leg.sid), ['Goodbye'])
        leg.status = 'completed'
        self.assertEqual(parent.telnyx_caption_data, {'phase': 'stopping', 'operator': self.connect_user.id})
        self.assertFalse(self.reader.telnyx_live_captions(leg.sid))
        parent.status = 'completed'
        self.assertFalse(parent.telnyx_caption_data)

    def test_signed_history_routes_only_to_the_live_assistant(self):
        settings = self.env['connect.settings'].sudo()
        self.env['ir.config_parameter'].sudo().set_param(
            'connect_telnyx.provisioning_binding', settings._telnyx_installation_key())
        settings.set_param('telnyx_private_analysis', False)
        app = self.env['connect.telnyx.texml'].with_context(install_mode=True).create({
            'name': 'Briefing domain', 'code_type': 'model_method',
            'model': 'connect.telnyx.domain', 'method': 'route_call'})
        domain = self.env['connect.telnyx.domain'].with_context(no_telnyx_create=True).create({
            'friendly_name': 'Briefing desk', 'subdomain': 'briefing-signature',
            'sid': 'connection-briefing', 'application': app.id})
        self.connect_user.write({'telnyx_domain': domain.id, 'telnyx_client_enabled': True})
        self.connect_user.telnyx_client_username = 'live-reception'
        assistant = self.env['connect.telnyx.ai_assistant'].with_context(skip_telnyx_ai_sync=True).create({
            'name': 'Signed receptionist', 'sid': 'signed-brief', 'manager': self.connect_user.id,
            'check_registration_before_transfer': False, 'live_briefing': True, 'record_calls': True,
        })
        call = self.env['connect.call'].create({
            'caller': '+12025550180', 'status': 'in-progress', 'direction': 'incoming',
            'telnyx_ai_assistant': assistant.id, 'routing_company_id': self.env.company.id,
            'telnyx_call_sid': 'brief-http',
        })
        self.env['connect.channel'].create({'sid': 'brief-http', 'call': call.id})
        url = f'/telnyx/webhook/assistant/{assistant.id}'
        variables = self._post_body(url + '/variables', json.dumps({'data': {'payload': {
            'call_control_id': 'brief-http', 'assistant_id': assistant.sid,
            'conversation_id': 'http-chat', 'telnyx_end_user_target': call.caller,
        }}}), content_type='application/json').json()['dynamic_variables']
        self.assertIn('?X-Odoo-Brief=', variables['transfer_targets'][0]['to'])
        body = urlencode({
            'CallSid': 'brief-http', 'CallSessionId': 'brief-http-session',
            'CallStatus': 'message_history_updated', 'Timestamp': datetime.now(timezone.utc).isoformat(),
            'MessageHistory': json.dumps([{'role': 'user', 'content': 'Need a bike repair'}]),
        })
        self.assertEqual(self._post_body(url + '/history', body, sign=False).status_code, 403)
        self.assertEqual(self._post_body('/telnyx/webhook/callstatus', body).status_code, 200)
        self.env.cache.invalidate()
        self.assertFalse(call.telnyx_briefing_session)
        self.assertEqual(self._post_body(url + '/history', body).status_code, 200)
        self.env.cache.invalidate()
        self.assertEqual(call.telnyx_briefing_session, 'brief-http-session')
        self.assertEqual(call.telnyx_briefing_data['lines'][0]['text'], 'Need a bike repair')
        self.assertEqual(call.status, 'in-progress')

    def test_rejected_call_status_returns_an_empty_body(self):
        """A handler must return a response body; returning False made
        Odoo answer 500."""
        response = self.url_open(
            '/telnyx/webhook/callstatus',
            data=urlencode([('CallSid', 'unsigned')]),
            headers={'Content-Type': 'application/x-www-form-urlencoded'})
        self.assertEqual(response.status_code, 200)

    def test_queue_code_requires_signed_domain_and_current_membership(self):
        app = self.env['connect.telnyx.texml'].with_context(install_mode=True).create({
            'name': 'Agent domain', 'code_type': 'model_method',
            'model': 'connect.telnyx.domain', 'method': 'route_call'})
        domain = self.env['connect.telnyx.domain'].with_context(no_telnyx_create=True).create({
            'friendly_name': 'Queue desk', 'subdomain': 'queue-signature',
            'sid': 'connection-queue', 'application': app.id})
        self.connect_user.write({'telnyx_domain': domain.id, 'telnyx_client_enabled': True})
        # Changing domains invalidates the previous credentials.
        self.connect_user.telnyx_client_username = 'agent-queue-test'
        queue = self.env['connect.telnyx.queue'].create({
            'name': 'Lab', 'agent_codes': True, 'direct_agents': [(4, self.connect_user.id)]})
        self.env['connect.telnyx.exten'].create({
            'number': '8960', 'dst': f'connect.telnyx.queue,{queue.id}'})

        def dial(prefix, sid, sign=True, host=domain.domain_name, sender='agent-queue-test'):
            return self._post_body(f'/telnyx/webhook/texml/{app.id}', urlencode({
                'To': f'sip:*{prefix}*{queue.exten.number}@{host}', 'From': f'sip:{sender}@sip.telnyx.com',
                'CallSid': sid, 'CallStatus': 'initiated', 'Direction': 'inbound'}), sign=sign).text

        self.assertIn('Invalid Telnyx request', dial(72, 'unsigned', sign=False))
        self.assertIn('unavailable', dial(72, 'unknown-phone', sender='unknown'))
        self.assertIn('unavailable', dial(72, 'wrong-domain', host='other.sip.telnyx.com'))
        self.assertIn('Signed out.', dial(72, 'agent-out'))
        self.assertIn('Signed in.', dial(71, 'agent-in'))
        self.assertIn('Paused.', dial(73, 'agent-break'))
        self.assertIn('Signed in.', dial(74, 'agent-resume'))
        self.assertIn('Signed out.', dial(72, 'agent-out'))
        compat.invalidate_recordset(self.connect_user)
        current = self.connect_user._queue_presence(queue)
        self.assertEqual(current['state'], 'ready')
        self.assertEqual(current['revision'], 4)
        for size in (16, 18):
            queue.exten.number = '8' * size
            desk = queue.with_user(self.connect_user.user).my_queues()
            self.assertTrue(next(item['codes'] for item in desk['queues'] if item['id'] == queue.id))
            self.assertIn('Signed out.', dial(72, f'agent-long-out-{size}'))
            self.assertIn('Signed in.', dial(71, f'agent-long-in-{size}'))
        self.env['connect.settings'].sudo().set_param('telnyx_verify_requests', False)
        self.assertIn('unavailable', dial(72, 'disabled-signatures', sign=False))

    def test_signed_mailbox_callback_cannot_redirect_message(self):
        box = self.env['connect.telnyx.mailbox'].create({
            'name': 'Signed voicemail', 'owner_id': self.connect_user.user.id})
        number = self.env['connect.telnyx.number'].create({
            'phone_number': '+12025550186', 'destination': 'mailbox', 'mailbox': box.id})
        sid = 'signed-mailbox'
        response = self._post_body('/telnyx/webhook/number', urlencode({
            'To': number.phone_number, 'From': '+12025550184', 'Direction': 'inbound',
            'CallSid': sid, 'CallStatus': 'initiated'}))
        xml = ElementTree.fromstring(response.content)
        self.assertEqual([node.tag for node in xml], ['Say', 'Record', 'Hangup'])
        self.assertTrue(xml.find('Record').get('action').endswith('/webhook/callaction'))
        call = self.env['connect.call']._telnyx_call_for_sid(sid)
        self.assertEqual(call.telnyx_mailbox_id, box)
        path = '/telnyx/webhook/vm_recordingstatus'
        data = urlencode({'CallSid': sid, 'RecordingSid': 'vm_test_1', 'RecordingDuration': '9',
                          'RecordingStatus': 'completed', 'mailbox_id': '0'})
        self._post_body(path, data, sign=False)
        self._post_body('/telnyx/webhook/recordingstatus', data)
        self.assertFalse(self.env['connect.recording'].search([('sid', '=', 'vm_test_1')]))
        self.assertFalse(self.env['connect.telnyx.voicemail'].search([('call_id', '=', call.id)]))
        for _ in range(2):
            self.assertEqual(self._post_body(path, data).status_code, 200)
        msg = self.env['connect.telnyx.voicemail'].search([('call_id', '=', call.id)])
        self.assertEqual(len(msg), 1)
        self.assertEqual(msg.mailbox_id, box)
        self.assertEqual(msg.duration, 9)
        self.assertFalse(call.voicemail_url)

    def test_mailbox_signed_pin_and_single_use_session(self):
        from unittest.mock import patch
        from odoo import release
        field = 'group_ids' if release.version_info[0] >= 19 else 'groups_id'
        self.connect_user.user.write({field: [(4, self.env.ref('connect.group_user').id)]})
        app = self.env['connect.telnyx.texml'].with_context(install_mode=True).create({
            'name': 'Voicemail domain', 'code_type': 'model_method',
            'model': 'connect.telnyx.domain', 'method': 'route_call'})
        domain = self.env['connect.telnyx.domain'].with_context(no_telnyx_create=True).create({
            'friendly_name': 'Voicemail desk', 'subdomain': 'vm-signature',
            'sid': 'connection-voicemail', 'application': app.id})
        self.connect_user.write({'telnyx_domain': domain.id, 'telnyx_client_enabled': True})
        self.connect_user.telnyx_client_username = 'voicemail-test'
        box = self.env['connect.telnyx.mailbox'].create({
            'name': 'Personal phone', 'owner_id': self.connect_user.user.id, 'phone_pin': '010203'})
        self.env['connect.telnyx.exten'].create({
            'number': '8960', 'dst': f'connect.telnyx.mailbox,{box.id}'})
        self.env['connect.telnyx.voicemail'].create({
            'mailbox_id': box.id, 'recording_id': 'test-mailbox-phone'})
        request = {'To': f'sip:*98*8960@{domain.domain_name}', 'From': 'sip:voicemail-test@sip.telnyx.com',
                   'CallSid': 'vm-pin-signed', 'CallStatus': 'initiated', 'Direction': 'inbound'}
        answer = self._post_body(f'/telnyx/webhook/texml/{app.id}', urlencode(request))
        self.assertIn('Gather', answer.text)
        self.assertNotIn('010203', answer.text)
        self.assertNotIn('Play', answer.text)

        def keys(step, digits, sign=True):
            return self._post_body('/telnyx/webhook/mailbox/listen/%s' % step,
                                   urlencode(dict(request, Digits=digits)), sign=sign).text

        with patch.object(type(self.env['connect.settings']), '_telnyx_get_recording_download_url',
                          return_value='https://example.test/recording') as refresh:
            self.assertNotIn('Play', keys(1, '010203', sign=False))
            self.assertIn('Incorrect', keys(1, '123456'))
            self.assertNotIn('Play', keys(1, '010203'))
            refresh.assert_not_called()
            self.assertIn('<Play>https://example.test/recording', keys(2, '010203'))
            self.assertNotIn('Play', keys(2, '010203'))
            self.assertIn('Play', keys(3, '1'))
            self.assertIn('No more messages', keys(4, '2'))
            self.assertNotIn('Play', keys(5, '1'))
            self.assertEqual(refresh.call_count, 2)

    def test_signed_subscription_event_replay_order_and_no_contact_routing(self):
        from .common import subscription

        def notify(data, signed=True):
            result = self._post_body('/telnyx/webhook/message', json.dumps({'data': data}),
                                     sign=signed, content_type='application/json')
            self.assertEqual(result.status_code, 200)
            self.env.cache.invalidate()

        self.env['connect.settings'].sudo().set_param('telnyx_messaging_profile_id', 'sms-default')
        log = self.env['connect.telnyx.sms.consent'].sudo()
        latest = lambda: log._latest('+12025550137', 'sms-default')
        notify(subscription(), signed=False)
        self.assertFalse(latest())
        notify(subscription())
        notify(subscription())
        self.assertTrue(latest().blocked)
        self.assertEqual(log.search_count([('message_sid', '=', 'sms-stop')]), 1)
        self.assertFalse(self.env['connect.message'].sudo().search([('message_sid', '=', 'sms-stop')]))
        notify(subscription('START', 'sms-tie'))
        notify(subscription('UNSTOP', 'sms-older', time='2026-03-04T11:01:02.454+01:00'))
        notify(subscription('START', 'sms-unsigned', time='2026-03-04T10:01:03Z'), signed=False)
        self.assertTrue(latest().blocked)
        restart = subscription('custom', 'sms-start', time='2026-03-04T10:01:02.456Z')
        restart['payload']['autoresponse_type'] = 'START'
        notify(restart)
        self.assertFalse(latest().blocked)
        notify(subscription('OPT OUT', 'sms-late'))
        self.assertFalse(latest().blocked)
