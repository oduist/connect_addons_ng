import time
from unittest.mock import Mock, patch
from xml.etree import ElementTree

from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from .common import TelnyxTestCommon
from ..models.queue_agent import SIGNED_DOMAIN
from ..models.whatsapp_call import permission_state


@tagged('post_install', '-at_install')
class TestWhatsAppCalling(TelnyxTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('telnyx_account_sid', 'account-test')
        cls.settings.set_param('telnyx_verify_requests', True)
        cls.settings.set_param('display_telnyx_meta_access_token', 'dummy-token')
        cls.settings.set_param('telnyx_meta_version', 'v23.0')
        cls.settings.with_context(skip_protected_fields=True).set_param('telnyx_outbound_destinations', 'GB')
        cls.env['connect.telnyx.number'].get_number_app().with_context(
            skip_telnyx_sync=True).write({'sid': 'number-app-sid'})
        cls.source = '+48221230087'
        cls.dest = '+442071234567'
        cls.cid = cls.env['connect.telnyx.outgoing_callerid'].create({
            'number': cls.source, 'friendly_name': 'Shared test line'})
        cls.actor = cls._create_web_phone_user(
            'wa_voice_test', originate_provider='telnyx', telnyx_outgoing_callerid=cls.cid.id)
        cls._grant_group(cls.actor.user, 'connect.group_user')
        cls.line = cls.env['connect.telnyx.number'].with_context(no_telnyx_create=True).create({
            'phone_number': cls.source, 'sid': 'wa-line', 'routing_company_id': cls.env.company.id,
            'destination': 'user', 'user': cls.actor.id})
        cls.sender = cls.env['connect.telnyx.whatsapp_sender'].create({
            'number': cls.source, 'phone_number_id': '12345678', 'calling_enabled': True,
            'number_id': cls.line.id, 'voice_pilot': True})
        cls.actor.with_context(skip_telnyx_sync=True).write({'telnyx_whatsapp_sender_id': cls.sender.id})
        cls.contact = cls.env['res.partner'].create({
            'name': 'Customer', 'phone': cls.dest}).with_user(cls.actor.user)
        cls.calls = cls.env['connect.call'].with_user(cls.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)

    def setUp(self):
        super().setUp()
        self.status = 'granted'
        self.allowed = True
        self.enabled = True
        self.identity = self.source
        self.delivery = {'sid': 'wa-call'}
        self.submissions = []
        self.checks = []
        for obj, method, kwargs in [
                (type(self.settings), '_telnyx_api_request', {'side_effect': self.telnyx}),
                (type(self.settings), '_telnyx_check_binding', {'return_value': True}),
                (type(self.settings), '_get_telnyx_client', {'return_value': object()})]:
            p = patch.object(obj, method, **kwargs)
            p.start()
            self.addCleanup(p.stop)
        graph = patch('odoo.addons.connect_telnyx.models.whatsapp_call.requests.get', side_effect=self.graph)
        self.graph_mock = graph.start()
        self.addCleanup(graph.stop)

    def telnyx(self, method, path, **kwargs):
        if method == 'GET' and path == 'whatsapp/phone_numbers/%2B48221230087/calling_settings':
            return {'data': {'phone_number': self.source, 'enabled': self.enabled}}
        if method == 'POST' and path == 'texml/Accounts/account-test/Calls':
            self.submissions.append(kwargs)
            return self.delivery
        raise AssertionError((method, path))

    def graph(self, url, headers, params, timeout, allow_redirects):
        self.assertEqual(headers, {'Authorization': 'Bearer dummy-token'})
        self.assertFalse(allow_redirects)
        response = Mock(status_code=200)
        root = 'https://graph.facebook.com/v23.0/12345678'
        if url == root:
            response.json.return_value = {'id': '12345678', 'display_phone_number': self.identity}
        else:
            self.assertEqual(url, root + '/call_permissions')
            self.assertEqual(params, {'user_wa_id': self.dest[1:]})
            self.checks.append(self.status)
            response.json.return_value = {
                'messaging_product': 'whatsapp', 'permission': {'status': self.status},
                'actions': [{'action_name': 'start_call', 'can_perform_action': self.allowed}]}
        return response

    def wizard(self):
        action = self.contact.action_telnyx_wa_call()
        return self.env[action['res_model']].with_user(self.actor.user).browse(action['res_id'])

    def test_confirm_rechecks_and_dials_sip_only(self):
        self.assertTrue(self.contact.telnyx_wa_voice)
        wiz = self.wizard()
        with self.assertRaises(UserError):
            wiz.action_start_voice()
        wiz.action_check_voice_permission()
        self.assertEqual(wiz.voice_state, 'granted')
        self.assertFalse(self.submissions)
        wiz.action_start_voice()
        self.assertEqual(self.checks, ['granted', 'granted'])
        self.assertTrue(self.submissions[0]['idempotency_key'])
        payload = self.submissions[0]['payload']
        self.assertIn(self.actor.telnyx_client_username, payload['To'])
        self.assertEqual(payload['From'], self.source)
        root = ElementTree.fromstring(payload['Texml'])
        self.assertIsNone(root.find('.//Number'))
        self.assertEqual(root.find('.//Sip').text, 'sip:+442071234567@whatsapp-48221230087.sip.telnyx.com')
        with self.assertRaises(UserError):
            wiz.action_start_voice()
        self.assertEqual(len(self.submissions), 1)
        with patch.object(type(self.calls), 'register_call'):
            call = self.calls.sudo().browse(self.calls._on_telnyx_call_status({
                'CallSid': 'wa-call', 'Direction': 'outbound-api', 'CallStatus': 'ringing',
                'From': self.source, 'To': payload['To']}))
        self.assertEqual(call.telnyx_wa_kind, 'outbound')
        self.assertEqual(call.call_type, 'whatsapp')
        self.assertEqual(self.env['connect.channel'].search([('sid', '=', 'wa-call')]).call_type, 'whatsapp')
        self.assertEqual(call.partner, self.contact)
        with self.assertRaises(AccessError):
            call.with_user(self.actor.user).write({'telnyx_wa_kind': False})

    def test_inbound_shared_never_grants_permission(self):
        request = {'CallSid': 'shared-line', 'Direction': 'inbound', 'CallStatus': 'ringing',
                   'From': self.dest, 'To': self.source, 'Called': self.source}
        with patch.object(type(self.calls), 'register_call'):
            call = self.calls.sudo().browse(self.calls._on_telnyx_call_status(request))
        self.assertEqual(call.telnyx_wa_kind, 'shared')
        self.assertEqual(call.call_type, 'phone')
        self.status = 'denied'
        wiz = self.wizard()
        wiz.action_check_voice_permission()
        self.assertEqual(wiz.voice_state, 'denied')
        with self.assertRaises(UserError):
            wiz.action_start_voice()
        self.assertFalse(self.submissions)

    def test_revocation_and_credential_protection(self):
        self.assertFalse(self.settings.with_user(self.actor.user).get_param('telnyx_meta_access_token'))
        wiz = self.wizard()
        with self.assertRaises(AccessError):
            wiz.write({'voice_state': 'granted'})
        wiz.action_check_voice_permission()
        self.status = 'revoked'
        wiz.action_start_voice()
        self.assertEqual(wiz.voice_state, 'revoked')
        self.identity = self.dest
        wiz.action_check_voice_permission()
        self.assertEqual(wiz.voice_state, 'unknown')
        self.enabled = False
        wiz.action_check_voice_permission()
        self.assertEqual(wiz.voice_state, 'disabled')
        self.assertFalse(self.submissions)

    def test_invalid_or_limited_grants(self):
        result = {'messaging_product': 'whatsapp', 'permission': {'status': 'granted'},
                  'actions': [{'action_name': 'start_call', 'can_perform_action': False}]}
        self.assertEqual(permission_state(result), 'limited')
        result['actions'][0]['can_perform_action'] = 'true'
        self.assertEqual(permission_state(result), 'unknown')
        result['actions'][0]['can_perform_action'] = True
        result['permission']['expiration_time'] = int(time.time()) - 1
        self.assertEqual(permission_state(result), 'expired')
        self.assertEqual(permission_state({}), 'unknown')

    def test_conflicting_call_receipts_require_review(self):
        for result in ({'data': {'sid': 'wa-call'}, 'errors': ['failed']},
                       {'data': {'sid': 'wa-call', 'error': 'uncertain'}}):
            wiz = self.wizard()
            wiz.action_check_voice_permission()
            self.delivery = result
            wiz.action_start_voice()
            self.assertEqual(wiz.voice_state, 'review')
            with self.assertRaises(UserError):
                wiz.action_start_voice()
            self.assertFalse(self.env['connect.channel'].search([('sid', '=', 'wa-call')]))

    def test_no_retry_or_change_of_contact(self):
        wiz = self.wizard()
        wiz.action_check_voice_permission()
        self.delivery = {}
        wiz.action_start_voice()
        self.assertEqual(wiz.voice_state, 'review')
        with self.assertRaises(UserError):
            wiz.action_start_voice()
        other = self.wizard()
        other.action_check_voice_permission()
        self.contact.sudo().phone = '+442071234568'
        with self.assertRaises(UserError):
            other.action_start_voice()
        self.assertEqual(len(self.submissions), 1)

    def test_wrong_sender_and_disabled_or_restricted_line(self):
        self.sender.voice_pilot = False
        with self.assertRaises(UserError):
            self.wizard()
        self.sender.voice_pilot = True
        self.contact.sudo().phone = '+12025550144'
        with self.assertRaises(UserError):
            self.wizard()
        self.contact.sudo().phone = self.dest
        self.actor.with_context(skip_telnyx_sync=True).write({'telnyx_outgoing_callerid': False})
        with self.assertRaises(UserError):
            self.wizard()
        self.graph_mock.assert_not_called()
        self.assertFalse(self.submissions)
