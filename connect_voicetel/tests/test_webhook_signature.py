# -*- coding: utf-8 -*-
"""VoiceML signature validation on webhook URLs that carry a query string.

VoiceTel signs the request URL — query string included — plus the POST body
parameters. Odoo merges the query string into the route kwargs, so
validating with those counts every query parameter twice: the
``?done_callflows=`` marker on the ``<Dial>`` action URL made every rejected
call answer "Invalid VoiceTel request!".
"""
from contextlib import nullcontext
from unittest.mock import patch

from voiceml.webhooks import RequestValidator

from odoo.tests import HttpCase, tagged, new_test_user

API_KEY = 'sig_test_api_key'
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
        settings.set_param('voicetel_api_key', API_KEY)
        settings.set_param('voicetel_verify_requests', True)
        odoo_user = new_test_user(cls.env, login='sig_test_user')
        cls.pbx_user = cls.env['connect.user'].with_context(
            no_clear_cache=True, no_voicetel_create=True).create({
                'user': odoo_user.id,
                'voicetel_sip_enabled': False,
            })

    def _post(self, path, signed_path=None, payload=None):
        payload = payload or PAYLOAD
        url = self.base_url() + path
        # The controller https-izes the URL before validating, because that
        # is the scheme VoiceTel signed.
        signature = RequestValidator(API_KEY).compute_signature(
            (self.base_url() + (signed_path or path)).replace(
                'http:', 'https:', 1),
            payload,
        )
        return self.url_open(
            url, data=payload, headers={'X-Twilio-Signature': signature})

    def test_action_url_with_query_string_validates(self):
        response = self._post(
            '/voicetel/webhook/connect.user/call_action/{}'
            '?done_callflows=1'.format(self.pbx_user.id))

        self.assertEqual(response.status_code, 200)
        self.assertNotIn('Invalid VoiceTel request', response.text)

    def test_action_url_without_query_string_still_validates(self):
        response = self._post(
            '/voicetel/webhook/connect.user/call_action/{}'.format(
                self.pbx_user.id))

        self.assertEqual(response.status_code, 200)
        self.assertNotIn('Invalid VoiceTel request', response.text)

    def test_a_forged_status_callback_is_forbidden(self):
        for name in ('callstatus', 'recordingstatus', 'vm_recordingstatus', 'outgoing_callerid'):
            response = self.url_open(
                self.base_url() + '/voicetel/webhook/' + name, data=PAYLOAD,
                headers={'X-Twilio-Signature': 'forged'})
            self.assertEqual(response.status_code, 403, name)

    def test_encoded_query_is_signed_as_transmitted(self):
        response = self._post(
            '/voicetel/webhook/connect.user/call_action/{}'
            '?forward_to=%2B15550001111&next=http://x'.format(self.pbx_user.id),
            signed_path='/voicetel/webhook/connect.user/call_action/{}'
                        '?forward_to=%2B15550001111&next=http://x'.format(self.pbx_user.id))
        self.assertNotIn('Invalid VoiceTel request', response.text)

    def test_a_forged_signature_is_still_rejected(self):
        """The fix must not turn validation off."""
        response = self._post(
            '/voicetel/webhook/connect.user/call_action/{}'
            '?done_callflows=1'.format(self.pbx_user.id),
            signed_path='/voicetel/webhook/connect.user/call_action/{}'
                        '?done_callflows=999'.format(self.pbx_user.id),
        )

        self.assertIn('Invalid VoiceTel request', response.text)

    def test_events_of_one_call_or_message_share_a_lock(self):
        leg = {'CallSid': 'CAparent', 'CallStatus': 'ringing', 'Caller': '+15550001111',
               'Called': '+15550002222', 'To': '+15550002222', 'Direction': 'inbound'}
        child = dict(leg, CallSid='CAchild', ParentCallSid='CAparent')
        recording = {'CallSid': 'CAparent', 'RecordingSid': 'RElock', 'RecordingStatus': 'absent'}
        inbound = {'SmsStatus': 'received', 'MessageSid': 'SMlock', 'From': '+15550001111'}
        receipt = {'SmsStatus': 'sent', 'MessageSid': 'SMlock', 'From': '+15550002222'}
        with patch('odoo.addons.connect_voicetel.controllers.voicetel_webhooks._event_lock',
                   side_effect=lambda key: nullcontext()) as lock:
            for name, payload in (
                    ('number', leg), ('callstatus', child), ('recordingstatus', recording),
                    ('message', inbound), ('message', receipt)):
                response = self._post('/voicetel/webhook/' + name, payload=payload)
                self.assertEqual(response.status_code, 200, name)
        self.assertEqual([call.args[0] for call in lock.call_args_list],
                         ['CAparent', 'CAparent', 'RElock', '+15550001111', 'SMlock'])

    def test_locked_events_are_stored_in_one_call(self):
        leg = {'CallSid': 'CAlocked', 'CallStatus': 'ringing', 'Caller': '+15550001111',
               'Called': '+15550002222', 'To': '+15550002222', 'Direction': 'inbound'}
        child = dict(leg, CallSid='CAlockedchild', ParentCallSid='CAlocked', Direction='outbound-dial')
        for name, payload in (('number', leg), ('callstatus', child), ('callstatus', child)):
            self.assertEqual(
                self._post('/voicetel/webhook/' + name, payload=payload).status_code, 200)
        legs = self.env['connect.channel'].search([('sid', 'in', ['CAlocked', 'CAlockedchild'])])
        self.assertEqual(len(legs), 2)
        self.assertEqual(len(legs.call), 1)
