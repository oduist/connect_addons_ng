# -*- coding: utf-8 -*-
"""Twilio signature validation on webhook URLs that carry a query string.

Twilio signs the request URL — query string included — plus the POST body
parameters. Odoo merges the query string into the route kwargs, so
validating with those counts every query parameter twice: the
``?done_callflows=`` marker on the ``<Dial>`` action URL made every rejected
call answer "Invalid Twilio request!".
"""
from unittest.mock import patch

from odoo.addons.connect import compat
from twilio.request_validator import RequestValidator

from odoo.exceptions import UserError
from odoo.addons.connect.system_parameters import set_system_param
from odoo.tests import HttpCase, tagged, new_test_user

AUTH_TOKEN = 'sig_test_auth_token'
PAYLOAD = {
    'AccountSid': 'ACtest',
    'CallSid': 'CAsignaturetest',
    'CallStatus': 'in-progress',
    'DialCallStatus': 'busy',
}


@tagged('post_install', '-at_install')
class TestWebhookSignature(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        settings = cls.env['connect.settings'].sudo()
        settings.set_param('twilio_signature_mode', 'token')
        settings.set_param('auth_token', AUTH_TOKEN)
        settings.set_param('account_sid', 'ACtest')
        settings.set_param('twilio_verify_requests', True)
        odoo_user = new_test_user(cls.env, login='sig_test_user')
        cls.pbx_user = cls.env['connect.user'].with_context(
            no_clear_cache=True, no_twilio_create=True).create({
                'user': odoo_user.id,
                'sip_enabled': False,
                'client_enabled': False,
            })

    def _post(self, path, signed_path=None):
        url = self.base_url() + path
        # The controller https-izes the URL before validating, because that
        # is the scheme Twilio signed.
        signature = RequestValidator(AUTH_TOKEN).compute_signature(
            (self.base_url() + (signed_path or path)).replace(
                'http:', 'https:'),
            PAYLOAD,
        )
        return self.url_open(
            url, data=PAYLOAD, headers={'X-Twilio-Signature': signature})

    def test_action_url_with_query_string_validates(self):
        response = self._post(
            '/twilio/webhook/connect.user/call_action/{}'
            '?done_callflows=1'.format(self.pbx_user.id))

        self.assertEqual(response.status_code, 200)
        self.assertNotIn('Invalid Twilio request', response.text)

    def test_action_url_without_query_string_still_validates(self):
        response = self._post(
            '/twilio/webhook/connect.user/call_action/{}'.format(
                self.pbx_user.id))

        self.assertEqual(response.status_code, 200)
        self.assertNotIn('Invalid Twilio request', response.text)

    def test_a_forged_signature_is_still_rejected(self):
        """The fix must not turn validation off."""
        response = self._post(
            '/twilio/webhook/connect.user/call_action/{}'
            '?done_callflows=1'.format(self.pbx_user.id),
            signed_path='/twilio/webhook/connect.user/call_action/{}'
                        '?done_callflows=999'.format(self.pbx_user.id),
        )

        self.assertIn('Invalid Twilio request', response.text)

    def test_signed_queue_and_call_permission(self):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('account_sid', 'ACtest')
        queue = self.env['connect.twilio.queue'].create({'name': 'Signed queue'})

        def post(path, data):
            url = self.base_url() + '/twilio/webhook/' + path
            signature = RequestValidator(AUTH_TOKEN).compute_signature(url.replace('http:', 'https:'), data)
            return self.url_open(url, data=data, headers={'X-Twilio-Signature': signature})

        path = 'queue/%s/render_wait_app' % queue.id
        data = dict(PAYLOAD, AccountSid='ACtest', QueuePosition='2')
        self.assertIn('Pause', post(path, data).text)
        self.assertEqual(post(path, dict(data, AccountSid='ACother')).status_code, 403)
        self.assertEqual(self.url_open('/twilio/webhook/' + path, data=data).status_code, 403)
        reply = {'AccountSid': 'ACtest', 'From': 'whatsapp:+12025550129', 'To': 'whatsapp:+12025550128',
                 'MessageSid': 'SMsigned', 'SmsStatus': 'received', 'Body': 'VOICE_CALL_REQUEST',
                 'ButtonPayload': 'ACCEPTED', 'CallPermissionIsPermanent': 'true'}
        self.assertEqual(post('message', reply).status_code, 200)
        grants = self.env['connect.twilio.whatsapp.permission']
        self.assertEqual(grants._state('ACtest', '+12025550128', '+12025550129'), 'accepted')

    def test_signed_queue_digit_and_wrong_binding(self):
        self.env['connect.settings'].sudo().set_param('account_sid', 'ACtest')
        queue = self.env['connect.twilio.queue'].create({'name': 'Digit queue', 'exit_digit': '0'})

        def post(path, **values):
            url = self.base_url() + '/twilio/webhook/queue/%s/%s' % (queue.id, path)
            data = dict(PAYLOAD, AccountSid='ACtest', QueuePosition='2', QueueSid='QUfirst')
            data.update(values)
            signature = RequestValidator(AUTH_TOKEN).compute_signature(url.replace('http:', 'https:'), data)
            return self.url_open(url, data=data, headers={'X-Twilio-Signature': signature})

        self.assertIn('Gather', post('render_wait_app').text)
        self.assertEqual(post('render_wait_app', QueueSid='QUother').status_code, 403)
        entry = self.env['connect.twilio.queue.entry'].search([('queue_id', '=', queue.id)])
        path = 'digit/%s' % entry.id
        self.assertIn('Hangup', post(path, Digits='0', CallSid='CAother').text)
        self.assertIn('Leave', post(path, Digits='0').text)
        self.assertEqual(post('redirect/%s' % entry.id, AccountSid='ACother').status_code, 403)
        self.assertEqual(post('unsupported/%s' % entry.id).status_code, 404)
        self.assertEqual(post('on_action', QueueResult='leave').status_code, 200)
        compat.invalidate_recordset(entry)
        self.assertEqual((entry.exit_reason, entry.result), ('digit', 'leave'))

    def test_conference_event_signature_account_and_leg(self):
        from uuid import uuid4

        settings = self.env['connect.settings'].sudo()
        account = 'AC' + uuid4().hex
        settings.set_param('account_sid', account)
        root = self.env['connect.channel'].sudo().create({
            'sid': 'CA' + uuid4().hex, 'status': 'ringing', 'technical_direction': 'inbound',
            'twilio_account_sid': account, 'called': '+12025550129', 'caller': '+12025550128'})
        self.env['connect.call'].sudo().process_call_event(root)
        room = self.env['connect.twilio.conference'].sudo().create({
            'root_id': root.id, 'customer_id': root.id, 'account_sid': account,
            'call_id': root.call.id, 'caller_id': root.called})
        root.write({'twilio_room_id': room.id, 'twilio_role': 'customer', 'twilio_label': uuid4().hex})
        base = dict(AccountSid=account, ConferenceSid='CF' + uuid4().hex, FriendlyName=room.name,
                    StatusCallbackEvent='conference-start')

        def post(path, payload, signed=True):
            url = self.base_url() + '/twilio/webhook/conference/%s/%s' % (room.id, path)
            signature = RequestValidator(AUTH_TOKEN).compute_signature(url.replace('http:', 'https:'), payload)
            return self.url_open(url, data=payload, headers={'X-Twilio-Signature': signature if signed else 'bad'})

        self.assertEqual(post('event', base, False).status_code, 403)
        self.assertEqual(post('event', dict(base, AccountSid='AC' + uuid4().hex)).status_code, 403)
        self.assertEqual(post('event', dict(base, FriendlyName='wrong')).status_code, 403)
        self.assertEqual(post('event', base).status_code, 200)
        joined = dict(base, CallSid=root.sid, ParticipantLabel=root.twilio_label,
                      StatusCallbackEvent='participant-join')
        self.assertEqual(post('event', joined).status_code, 200)
        self.assertEqual(post('event', dict(joined, CallSid='CA' + uuid4().hex)).status_code, 403)
        self.assertEqual(post('leg/999999999', joined).status_code, 403)
        self.assertEqual(post('other', joined).status_code, 404)
        with patch.object(type(room), '_recording_event', side_effect=UserError('not ready')):
            self.assertEqual(post('recording', base).status_code, 503)
        settings.set_param('twilio_verify_requests', False)
        self.assertEqual(post('event', joined).status_code, 403)

    def test_signed_voice_callbacks(self):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('account_sid', 'ACtest')
        flow = self.env['connect.twilio.callflow'].create({'name': 'Signed flow', 'gather_input': True})
        data = dict(PAYLOAD, AccountSid='ACtest', CallSid='CA' + 'a' * 32,
                    Caller='+12025550129', Called='+12025550120', Direction='inbound')

        def signed(path, values):
            url = self.base_url() + '/twilio/webhook/' + path
            signature = RequestValidator(AUTH_TOKEN).compute_signature(url.replace('http:', 'https:'), values)
            return self.url_open(url, data=values, headers={'X-Twilio-Signature': signature})

        path = 'callflow/%s/manager' % flow.id
        for route in ('amd', path):
            self.assertEqual(self.url_open('/twilio/webhook/' + route, data=data).status_code, 403)
            self.assertEqual(signed(route, dict(data, AccountSid='ACother')).status_code, 403)
        self.assertIn('<Gather', signed(path, data).text)
        self.assertEqual(signed('amd', dict(data, AnsweredBy='bogus')).status_code, 400)
        self.assertEqual(signed('amd', dict(data, AnsweredBy='human')).status_code, 200)
        self.assertEqual(signed('callstatus', data).status_code, 200)
        channel = self.env['connect.channel'].search([('sid', '=', data['CallSid'])])
        self.assertEqual(channel.call.twilio_answered_by, 'human')
        self.assertEqual(channel.call.twilio_root_sid, data['CallSid'])
        settings.set_param('twilio_verify_requests', False)
        self.assertEqual(signed('amd', dict(data, AnsweredBy='fax')).status_code, 403)

    def test_signed_json_voice_receipt_binds_raw_body_and_leg(self):
        import json
        from uuid import uuid4

        settings = self.env['connect.settings'].sudo()
        account = 'AC' + uuid4().hex
        settings.set_param('account_sid', account)
        settings.set_param('twilio_sdk_messages', True)
        notice = uuid4().hex
        leg = self.env['connect.channel'].sudo().create({
            'call': self.env['connect.call'].sudo().create({}).id, 'sid': 'CA' + uuid4().hex,
            'twilio_account_sid': account, 'twilio_sdk_subscription': 'ZY' + uuid4().hex,
            'twilio_sdk_notice': notice, 'status': 'in-progress', 'to': 'client:recipient'})
        payload = dict(AccountSid=account, CallSid=leg.sid, Sid='KX' + uuid4().hex,
                       SequenceNumber='0', ContentType='application/json',
                       Content=json.dumps({'type': 'connect.note.ack', 'id': notice}))

        def post(data, *, tamper=False, unsigned_body=False):
            raw = json.dumps(data, indent=2)
            validator = RequestValidator(AUTH_TOKEN)
            url = self.base_url() + '/twilio/webhook/voice_message'
            if not unsigned_body:
                url += '?bodySHA256=' + validator.compute_hash(raw)
            signature = validator.compute_signature(url.replace('http:', 'https:'), {})
            return self.url_open(url, data=raw + (' ' if tamper else ''), headers={
                'Content-Type': 'application/json', 'X-Twilio-Signature': signature})

        self.assertEqual(post(payload, tamper=True).status_code, 403)
        self.assertEqual(post(payload, unsigned_body=True).status_code, 403)
        self.assertEqual(post(dict(payload, AccountSid='ACother')).status_code, 403)
        self.assertEqual(post(dict(payload, CallSid='CA' + uuid4().hex)).status_code, 400)
        self.assertEqual(post(dict(payload, Content='{"type":"connect.hangup"}')).status_code, 400)
        self.assertEqual(post(dict(payload, Content='{"type":"connect.note.ack","id":"old"}')).status_code, 200)
        compat.invalidate_recordset(leg)
        self.assertFalse(leg.twilio_sdk_ack_at)
        self.assertEqual(post(payload).status_code, 200)
        self.assertEqual(post(payload).status_code, 200)
        compat.invalidate_recordset(leg)
        self.assertEqual(leg.twilio_sdk_ack_sid, payload['Sid'])
        self.assertEqual(leg.twilio_sdk_sequence, 1)
        settings.set_param('twilio_verify_requests', False)
        self.assertEqual(post(payload).status_code, 403)

    def test_signed_whatsapp_browser_domain_and_application(self):
        from xml.etree import ElementTree
        from uuid import uuid4

        settings = self.env['connect.settings'].sudo()
        account = 'AC' + uuid4().hex
        for key, value in {'account_sid': account, 'twilio_auto_sync': False,
                           'twilio_browser_whatsapp': True}.items():
            settings.set_param(key, value)
        set_system_param(self.env, 'connect.api_url', 'https://calls.example.org/')
        settings.invalidate_cache(['api_url'])
        domain = self.env['connect.twilio.domain'].with_context(no_twilio_create=True).create({
            'friendly_name': 'Signed WhatsApp', 'subdomain': 'signedwhatsapp'})
        sender = self.env['connect.whatsapp_sender'].create({'number': '+12025550180', 'status': 'ONLINE'})
        self.pbx_user.write({'username': 'signedagent', 'domain': domain.id, 'client_enabled': True,
                             'whatsapp_sender_id': sender.id})
        caller = 'client:' + self.pbx_user.get_client_identity()
        target = '+12025550187'
        data = {'Caller': caller, 'From': caller, 'AccountSid': account, 'Direction': 'inbound',
                'CallStatus': 'in-progress', 'To': 'whatsapp:' + target, 'Called': 'whatsapp:' + target,
                'ConnectWaSender': sender.number}
        grant = self.env['connect.twilio.whatsapp.permission'].create({
            'account_sid': account, 'message_sid': 'SM' + uuid4().hex, 'sender': sender.number,
            'recipient': target, 'decision': 'accepted'})

        def post(path, **values):
            url = self.base_url() + '/twilio/webhook/' + path
            payload = dict(data, CallSid='CA' + uuid4().hex, **values)
            signature = RequestValidator(AUTH_TOKEN).compute_signature(url.replace('http:', 'https:'), payload)
            return self.url_open(url, data=payload, headers={'X-Twilio-Signature': signature})

        for path in ('domain', 'twiml/%s' % domain.application.id):
            self.assertEqual(post(path, AccountSid='ACforeign').status_code, 403)
            self.assertNotIn('<Dial', self.url_open('/twilio/webhook/' + path, data=data).text)
            response = post(path)
            self.assertEqual(response.status_code, 200)
            dial = ElementTree.fromstring(response.text).find('Dial')
            self.assertIsNotNone(dial, response.text)
            self.assertEqual(dial.attrib['callerId'], 'whatsapp:' + sender.number)
            self.assertEqual(dial.find('WhatsApp').text, target)
        grant.decision = 'rejected'
        self.assertNotIn('<Dial', post('domain').text)

    def test_signed_callbacks_pin_account_and_deny_ambiguous_identity(self):
        for path in ('message', 'message_status', 'domain', 'recordingstatus', 'outgoing_callerid',
                     'callaction', 'callstatus', 'number', 'twiml/1', 'vm_recordingstatus',
                     'connect.user/call_action/%s' % self.pbx_user.id):
            url = self.base_url() + '/twilio/webhook/' + path
            for values in ({'CallSid': 'CAunknown'}, dict(PAYLOAD, AccountSid='ACforeign')):
                signature = RequestValidator(AUTH_TOKEN).compute_signature(url.replace('http:', 'https:'), values)
                result = self.url_open(url, data=values, headers={'X-Twilio-Signature': signature})
                self.assertEqual(result.status_code, 403, path)
        path = '/twilio/webhook/connect.user/call_action/%s' % self.pbx_user.id
        self.assertEqual(self._post(path + '?AccountSid=ACtest').status_code, 403)
        self.assertEqual(self._post(path + '?CallSid=CAother').status_code, 403)
        self.assertEqual(self._post(path + '?done_callflows=1%2C2&tag=%2B').status_code, 200)
        result = self._post('/twilio/webhook/res.users/call_action/1')
        self.assertIn('Hangup', result.text)

    def test_webhook_keys_pin_algorithm_and_support_overlap(self):
        settings = self.env['connect.settings'].sudo().search([], limit=1)
        settings.write({'twilio_webhook_key': 'webhooks_sharedkey_first',
                        'display_twilio_webhook_secret': 'test_primary',
                        'twilio_webhook_next_key': 'webhooks_sharedkey_second',
                        'display_twilio_webhook_next_secret': 'test_rotation',
                        'twilio_signature_algorithm': 'HMAC_SHA256', 'twilio_signature_mode': 'mixed'})
        path = '/twilio/webhook/connect.user/call_action/%s?done_callflows=1' % self.pbx_user.id
        url = self.base_url() + path

        def post(header, secret='test_primary', algorithm='HMAC_SHA256'):
            signature = RequestValidator(secret).compute_signature(url.replace('http:', 'https:'), PAYLOAD,
                                                                    algorithm=algorithm)
            return self.url_open(url, data=PAYLOAD, headers={'X-Twilio-Signature': signature,
                                 'X-Twilio-Webhooks-Signature-Settings': header}).status_code

        first = 'key=webhooks_sharedkey_first,algorithm=HMAC_SHA256'
        second = 'algorithm=HMAC_SHA256, key=webhooks_sharedkey_second'
        self.assertEqual(post(first), 200)
        self.assertEqual(post(second, 'test_rotation'), 200)
        self.assertEqual(post(second), 403)
        self.assertEqual(post(first, algorithm='HMAC_SHA1'), 403)
        self.assertEqual(post(first.replace('SHA256', 'SHA1'), algorithm='HMAC_SHA1'), 403)
        for header in (first + ',key=ignored', first + ',other=bad', first.split(',')[0],
                       first.replace('first', 'unconfigured'), first.replace('HMAC_SHA256', 'unknown')):
            self.assertEqual(post(header), 403)
            self.assertEqual(post(header, AUTH_TOKEN, 'HMAC_SHA1'), 403)
        self.assertEqual(self._post(path).status_code, 200)
        settings.twilio_signature_mode = 'shared'
        self.assertEqual(self._post(path).status_code, 403)
        self.assertEqual(post(first), 200)
        settings.twilio_signature_algorithm = 'HMAC_SHA1'
        self.assertEqual(post(first), 403)
        self.assertEqual(post(first.replace('SHA256', 'SHA1'), algorithm='HMAC_SHA1'), 200)
        settings.twilio_signature_mode = 'token'
        self.assertEqual(post(first.replace('SHA256', 'SHA1'), algorithm='HMAC_SHA1'), 403)
        self.assertEqual(self._post(path).status_code, 200)

    def test_shared_key_validates_json_bytes_on_sdk_receipts(self):
        import json
        settings = self.env['connect.settings'].sudo().search([], limit=1)
        settings.write({'twilio_signature_mode': 'shared', 'twilio_sdk_messages': True,
                        'twilio_webhook_key': 'webhooks_sharedkey_sdk',
                        'display_twilio_webhook_secret': 'sdk_test', 'twilio_signature_algorithm': 'HMAC_SHA256'})
        validator = RequestValidator('sdk_test')
        body = json.dumps({'AccountSid': 'ACtest'})
        path = '/twilio/webhook/voice_message?bodySHA256=' + validator.compute_hash(body)
        url = self.base_url() + path
        headers = {'Content-Type': 'application/json',
                   'X-Twilio-Webhooks-Signature-Settings': 'key=webhooks_sharedkey_sdk,algorithm=HMAC_SHA256',
                   'X-Twilio-Signature': validator.compute_signature(url.replace('http:', 'https:'), {},
                                                                    algorithm='HMAC_SHA256')}
        result = self.url_open(url, data=body, headers=headers)
        self.assertEqual(result.status_code, 400)
        self.assertIn('Invalid SDK acknowledgement', result.text)
        self.assertEqual(self.url_open(url, data=body + ' ', headers=headers).status_code, 403)

    def test_voicemail_reads_verified_audio_only(self):
        from unittest.mock import patch
        from twilio.rest import Client
        from .common import response

        account = 'AC' + '1' * 32
        settings = self.env['connect.settings'].sudo()
        settings.set_param('account_sid', account)
        call = self.env['connect.call'].create({'caller': '+12025550129', 'called': '+12025550128'})
        leg = 'CA' + '1' * 32
        self.env['connect.channel'].create({'sid': leg, 'call': call.id, 'twilio_account_sid': account})
        sid = 'RE' + 'e' * 32
        url = self.base_url() + '/twilio/webhook/vm_recordingstatus'
        form = dict(AccountSid=account, CallSid=leg, RecordingSid=sid, RecordingStatus='completed',
                    RecordingUrl='https://invalid.example/file', RecordingDuration='123')
        signature = RequestValidator(AUTH_TOKEN).compute_signature(url.replace('http:', 'https:'), form)
        source = 'https://api.twilio.com/2010-04-01/Accounts/%s/Recordings/%s' % (account, sid)
        row = dict(account_sid=account, sid=sid, call_sid=leg, source='RecordVerb',
                   media_url=source, duration='31', status='completed')
        client = Client(account, 'fixture')
        with patch.object(type(settings), 'get_client', return_value=client), \
                patch.object(client.http_client, 'request', side_effect=[
                    TimeoutError('private'), response(dict(row, source='DialVerb')), response(row)]) as http:
            self.assertEqual(self.url_open(url, data=form).status_code, 403)
            http.assert_not_called()
            for code, expected in ((503, False), (200, False), (200, source)):
                reply = self.url_open(url, data=form, headers={'X-Twilio-Signature': signature})
                self.assertEqual(reply.status_code, code)
                self.assertNotIn('private', reply.text)
                compat.invalidate_recordset(call)
                self.assertEqual(call.voicemail_url, expected)
        self.assertEqual(call.voicemail_duration, 31)

    def test_signed_json_link_events_require_the_requested_service(self):
        import json
        from uuid import uuid4

        from odoo import fields

        settings = self.env['connect.settings'].sudo()
        account = 'AC' + uuid4().hex
        service = 'MG' + uuid4().hex
        settings.set_param('account_sid', account)
        msg = self.env['connect.message'].sudo().create({
            'sender_user': self.env.uid, 'account_sid': account, 'message_sid': 'SM' + uuid4().hex,
            'messaging_service_sid': service, 'twilio_sender_policy': 'pool', 'status': 'sent',
            'from_number': 'Awaiting sender', 'to_number': '+12025550129', 'twilio_shorten_urls': True,
            'twilio_link_domain_sid': 'DN' + uuid4().hex})
        data = {'sms_sid': msg.message_sid, 'account_sid': account, 'messaging_service_sid': service,
                'event_type': 'preview', 'from': '+12025550128', 'to': msg.to_number,
                'link': 'https://site.example.org/private', 'click_time': fields.Datetime.now().isoformat() + 'Z'}

        def post(body, tamper=False):
            raw = json.dumps(body, indent=2)
            validator = RequestValidator(AUTH_TOKEN)
            url = self.base_url() + '/twilio/webhook/link_event?bodySHA256=' + validator.compute_hash(raw)
            signature = validator.compute_signature(url.replace('http:', 'https:'), {})
            return self.url_open(url, data=raw + (' ' if tamper else ''), headers={
                'Content-Type': 'application/json', 'X-Twilio-Signature': signature})

        self.assertEqual(post(data, tamper=True).status_code, 403)
        self.assertEqual(post(dict(data, account_sid='ACother')).status_code, 403)
        self.assertEqual(post(dict(data, click_time='invalid')).status_code, 400)
        self.assertEqual(post(dict(data, event_type='open')).status_code, 400)
        self.assertEqual(post(dict(data, messaging_service_sid='MG' + uuid4().hex)).status_code, 200)
        compat.invalidate_recordset(msg)
        self.assertFalse(msg.twilio_link_previewed)
        self.assertEqual(post(data).status_code, 200)
        compat.invalidate_recordset(msg)
        self.assertTrue(msg.twilio_link_previewed)
        self.assertFalse(msg.twilio_link_clicked)
        for _ in range(2):
            self.assertEqual(post(dict(data, event_type='click')).status_code, 200)
        compat.invalidate_recordset(msg)
        self.assertTrue(msg.twilio_link_clicked)
        self.assertEqual(msg.status, 'sent')
        self.assertEqual(msg.twilio_actual_sender, data['from'])
