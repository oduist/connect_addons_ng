# -*- coding: utf-8 -*-
import base64
import json
import time
from urllib.parse import urlencode

from odoo.tests import HttpCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestTelnyxWebhookSignature(HttpCase):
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

    def _post_body(self, path, body, sign=True, content_type='application/x-www-form-urlencoded'):
        body = body.encode() if isinstance(body, str) else body
        timestamp = str(int(time.time()))
        headers = {'Content-Type': content_type}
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

    def test_signed_form_webhook_is_accepted(self):
        response = self._post([
            ('To', '+15550001111'), ('From', '+15550002222'),
            ('CallSid', 'signed-call'), ('CallStatus', 'initiated')])
        self.assertEqual(response.status_code, 200)
        self.assertIn('<Reject', response.text)

    def test_unsigned_form_webhook_is_rejected(self):
        response = self._post([('To', '+15550001111')], sign=False)
        self.assertEqual(response.status_code, 200)
        self.assertIn('Invalid Telnyx request', response.text)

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

    def test_rejected_call_status_returns_an_empty_body(self):
        """A handler must return a response body; returning False made
        Odoo answer 500."""
        response = self.url_open(
            '/telnyx/webhook/callstatus',
            data=urlencode([('CallSid', 'unsigned')]),
            headers={'Content-Type': 'application/x-www-form-urlencoded'})
        self.assertEqual(response.status_code, 200)
