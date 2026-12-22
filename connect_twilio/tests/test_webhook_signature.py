# -*- coding: utf-8 -*-
"""Twilio signature validation on webhook URLs that carry a query string.

Twilio signs the request URL — query string included — plus the POST body
parameters. Odoo merges the query string into the route kwargs, so
validating with those counts every query parameter twice: the
``?done_callflows=`` marker on the ``<Dial>`` action URL made every rejected
call answer "Invalid Twilio request!".
"""
from twilio.request_validator import RequestValidator

from odoo.tests import HttpCase, tagged, new_test_user

AUTH_TOKEN = 'sig_test_auth_token'
PAYLOAD = {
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
        settings.set_param('auth_token', AUTH_TOKEN)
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
