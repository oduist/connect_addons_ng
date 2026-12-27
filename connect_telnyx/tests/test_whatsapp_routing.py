import base64
import time
from unittest.mock import patch
from urllib.parse import urlencode

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import HttpCase, new_test_user, tagged

from .common import PatcherCase, TelnyxTestCommon
from ..models.queue_agent import SIGNED_DOMAIN


SOURCE = '+48221230059'
CUSTOMER = '+442079460145'
ACCOUNT = 'whatsapp-account'
CONNECTION = '6519336489'
APP = 'https://odoo.example.test/telnyx/webhook/whatsapp/'


def route_fixture(env):
    settings = env['connect.settings'].sudo()
    settings.set_param('telnyx_account_sid', ACCOUNT)
    settings.set_param('telnyx_auto_sync', False)
    settings.set_param('telnyx_verify_requests', True)
    flow = env['connect.telnyx.callflow'].create({'name': 'Customer reception'})
    graph = [
        {'id': 'start', 'type': 'start', 'exits': {'next': 'menu'}},
        {'id': 'menu', 'type': 'menu', 'input': 'dtmf', 'prompt': 'For support, press one.',
         'choices': [{'key': '1'}], 'exits': {'key:1': 'end', 'invalid': 'end', 'silence': 'end'}},
        {'id': 'end', 'type': 'hangup', 'exits': {}}]
    version = flow.designer_save(graph, {}, 0)
    flow.designer_publish(version['revision'])
    return env['connect.telnyx.whatsapp_sender'].create({
        'number': SOURCE, 'phone_number_id': '13371337', 'waba_id': '500', 'calling_enabled': True,
        'byon_flow_id': flow.id})


def event(sid='whatsapp-incoming', **changes):
    return {'CallSid': sid, 'AccountSid': ACCOUNT, 'Direction': 'inbound', 'CallStatus': 'ringing',
            'ConnectionId': CONNECTION, 'From': CUSTOMER, 'To': SOURCE, **changes}


def inventory(method, path, **kwargs):
    assert method == 'GET'
    if path == 'whoami':
        return {'data': {'organization_id': ACCOUNT}}
    if path == 'whatsapp/phone_numbers/%2B48221230059/calling_settings':
        return {'data': {'phone_number': SOURCE, 'enabled': True}}
    if path == 'whatsapp/phone_numbers/%2B48221230059/calling_routing':
        return {'data': {'record_type': 'whatsapp_calling_routing',
                         'phone_number': SOURCE, 'connection_id': CONNECTION}}
    if path == 'texml_applications/' + CONNECTION:
        return {'data': {'id': CONNECTION, 'active': True, 'inbound': {'sip_subdomain': None},
                         'voice_url': APP + 'voice', 'voice_method': 'post', 'voice_fallback_url': None,
                         'status_callback': APP + 'status', 'status_callback_method': 'post'}}
    if path == 'phone_numbers':
        assert kwargs['params'] in ({'page[size]': 1, 'filter[connection_id]': CONNECTION},
                                    {'page[size]': 1, 'filter[phone_number]': SOURCE[1:]})
        return {'data': [], 'meta': {'total_results': 0}}
    raise AssertionError(path)


@tagged('post_install', '-at_install')
class TestWhatsAppRouting(TelnyxTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('telnyx_public_key', base64.b64encode(b'a' * 32).decode())
        cls.sender = route_fixture(cls.env)
        cls.employee = new_test_user(cls.env, login='wa_byo_employee', groups='base.group_user,connect.group_user')
        cls.admin = new_test_user(cls.env, login='wa_byo_admin', groups='base.group_user,connect.group_admin')
        cls.hook = cls.sender.with_user(cls.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)

    def setUp(self):
        super().setUp()
        self.api = self.startPatcher(patch.object(type(self.settings), '_telnyx_api_request', side_effect=inventory))

    def test_callback_urls_keep_the_deployment_prefix(self):
        with patch.object(type(self.settings), 'get_param', return_value='https://odoo.example.test/office'):
            self.assertEqual(self.sender.byon_voice_url, 'https://odoo.example.test/office/telnyx/webhook/whatsapp/voice')
            self.assertEqual(self.sender.byon_status_url, 'https://odoo.example.test/office/telnyx/webhook/whatsapp/status')

    def test_only_admin_can_check_dedicated_application(self):
        with self.assertRaises(AccessError):
            self.sender.with_user(self.employee).action_check_byon()
        with self.assertRaises(AccessError):
            self.sender.with_user(self.employee).read(['byon_flow_id'])
        with self.assertRaises(AccessError):
            self.sender.with_user(self.admin).write({'byon_connection': CONNECTION, 'byon_stamp': 'forged'})
        self.api.assert_not_called()
        self.assertIs(self.sender.with_user(self.admin).action_check_byon(), True)
        self.assertEqual(self.api.call_count, 6)
        self.assertEqual(self.sender.byon_status, 'active')
        self.assertEqual(self.sender.byon_connection, CONNECTION)
        self.assertFalse(self.sender.number_id)
        self.assertFalse(self.sender.voice_pilot)
        self.assertFalse(self.sender._byon_has_did())
        self.sender.write({'phone_number_id': 'different'})
        self.assertEqual(self.sender.byon_status, 'paused')

    def test_sync_without_a_business_account_keeps_the_route_active(self):
        self.sender.write({'waba_id': False})
        self.assertIs(self.sender.action_check_byon(), True)
        values = self.sender._prepare_vals_from_api({
            'phone_number': SOURCE, 'phone_number_id': '13371337', 'calling_enabled': True})
        self.assertIsNone(values['waba_id'])
        self.sender.with_context(skip_telnyx_sync=True).write(values)
        self.assertEqual(self.sender.byon_status, 'active')
        self.sender.with_context(skip_telnyx_sync=True).write(dict(values, waba_id='501'))
        self.assertEqual(self.sender.byon_status, 'paused')

    def test_recheck_pauses_drift_instead_of_trusting_last_success(self):
        for problem in ('missing', 'changed', 'fallback', 'sip', 'ordinary', 'status', 'aborted',
                        'owner', 'malformed', 'partial', 'disabled'):
            self.api.side_effect = inventory
            self.assertIs(self.sender.action_check_byon(), True)

            def carrier(method, path, **kwargs):
                response = inventory(method, path, **kwargs)
                if path.endswith('/calling_routing'):
                    if problem == 'missing':
                        response['data']['connection_id'] = None
                    if problem == 'changed':
                        response['data']['phone_number'] = CUSTOMER
                if path.startswith('texml_applications/'):
                    if problem == 'fallback':
                        response['data']['voice_fallback_url'] = 'https://other.invalid/private'
                    if problem == 'sip':
                        response['data']['inbound']['sip_subdomain'] = 'different'
                    if problem == 'status':
                        response['data']['status_callback'] = APP + 'voice'
                if path == 'phone_numbers' and problem == 'ordinary':
                    return {'data': [{'id': 'did'}], 'meta': {'total_results': 1}}
                if problem == 'aborted':
                    raise UserError('confidential')
                if problem == 'owner' and path == 'whoami':
                    response['data']['organization_id'] = 'different-account'
                if problem == 'malformed' and path == 'whoami':
                    return ['invalid']
                if problem == 'partial' and path == 'whoami':
                    return {'data': ['invalid']}
                if problem == 'disabled' and path.endswith('/calling_settings'):
                    response['errors'] = [{'detail': 'confidential'}]
                return response

            self.api.side_effect = carrier
            result = self.sender.action_check_byon()
            self.assertEqual(result['params']['type'], 'warning')
            self.assertNotIn('confidential', str(result))
            self.assertFalse(self.sender.byon_stamp)
            self.assertFalse(self.sender.byon_connection)
            self.assertIn('Reject', self.hook._byon_event(event(), progress=False))

    def test_key_rotation_requires_review_before_a_new_call(self):
        self.sender.action_check_byon()
        self.settings.set_param('telnyx_public_key', base64.b64encode(b'b' * 32).decode())
        self.assertIn('Reject', self.hook._byon_event(event(), progress=False))
        self.assertFalse(self.env['connect.channel'].search_count([('sid', '=', event()['CallSid'])]))
        self.assertIs(self.sender.action_check_byon(), True)
        self.assertIn('Gather', str(self.hook._byon_event(event(), progress=False)))

    def test_progress_can_classify_the_root_before_the_menu(self):
        self.sender.action_check_byon()
        self.hook._byon_event(event(CallStatus='in-progress'), progress=True)
        leg = self.env['connect.channel'].search([('sid', '=', event()['CallSid'])]).ensure_one()
        call = leg.call
        self.assertEqual((leg.call_type, call.call_type), ('whatsapp', 'whatsapp'))
        self.assertFalse(leg.telnyx_wa_started)
        self.assertIn('Gather', str(self.hook._byon_event(event(), progress=False)))
        self.assertEqual(leg.call, call)
        self.assertEqual(leg.status, 'in-progress')
        self.assertTrue(leg.telnyx_wa_started)
        self.assertIn('Hangup', self.hook._byon_event(event(), progress=False))

    def test_signed_root_routes_once_and_can_end_after_pause(self):
        self.sender.action_check_byon()
        self.api.reset_mock()
        self.assertIn('Gather', str(self.hook._byon_event(event(), progress=False)))
        leg = self.env['connect.channel'].search([('sid', '=', event()['CallSid'])]).ensure_one()
        self.assertEqual(leg.call.telnyx_wa_kind, 'inbound')
        self.assertEqual(leg.call.routing_company_id, self.env.company)
        self.assertEqual(leg.call.telnyx_flow_version, self.sender.byon_flow_id.published_version_id)
        self.assertIn('Hangup', self.hook._byon_event(event(), progress=False))
        self.assertIn('Reject', self.hook._byon_event(event(From='+442079460146'), progress=True))
        self.sender.with_user(self.admin).action_pause_byon()
        self.assertIn('Reject', self.hook._byon_event(event('paused'), progress=False))
        end = {'CallSid': leg.sid, 'AccountSid': ACCOUNT, 'CallStatus': 'completed', 'CallDuration': '14'}
        self.hook._byon_event(dict(end, CallerId='display label'), progress=True)
        self.assertEqual(leg.caller, CUSTOMER)
        self.assertEqual((leg.call_type, leg.call.call_type), ('whatsapp', 'whatsapp'))
        self.assertEqual(leg.status, 'completed')
        self.assertEqual(leg.duration, 14)
        self.assertEqual(leg.call.telnyx_wa_kind, 'inbound')
        self.api.assert_not_called()

    def test_wrong_root_cannot_create_a_call_or_enter_the_flow(self):
        self.sender.action_check_byon()
        self.api.reset_mock()
        self.assertIn('Reject', self.sender._byon_event(event(), progress=False))
        for change in [
                {'ConnectionId': ''}, {'ConnectionId': 'other'}, {'AccountSid': 'wrong'}, {'To': CUSTOMER},
                {'Called': CUSTOMER}, {'Caller': SOURCE}, {'From': 'sip:wrong@invalid'},
                {'ParentCallSid': 'parent'}, {'Direction': 'outbound-api'}, {'CallDuration': 'x'}]:
            self.assertIn('Reject', self.hook._byon_event(event(**change), progress=False))
        self.assertFalse(self.env['connect.channel'].search_count([('sid', '=', event()['CallSid'])]))
        self.api.assert_not_called()

    def test_inventory_collision_or_different_installation(self):
        self.sender.action_check_byon()
        params = self.env['ir.config_parameter'].sudo()
        key = 'connect_telnyx.provisioning_binding'
        previous = params.get_param(key)
        params.set_param(key, 'other')
        self.assertIn('Reject', self.hook._byon_event(event(), progress=False))
        params.set_param(key, previous)
        self.env['connect.telnyx.number'].with_context(no_telnyx_create=True).create({
            'phone_number': SOURCE, 'sid': 'ordinary-now', 'routing_company_id': self.env.company.id})
        self.assertIn('Reject', self.hook._byon_event(event(), progress=False))
        self.assertFalse(self.env['connect.channel'].search_count([('sid', '=', event()['CallSid'])]))
        self.assertEqual(self.sender.action_check_byon()['params']['type'], 'warning')

    def test_require_published_flow_from_current_company(self):
        draft = self.env['connect.telnyx.callflow'].create({'name': 'Unpublished'})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.sender.byon_flow_id = draft
        second = self.env['res.company'].create({'name': 'WhatsApp other company'})
        with self.assertRaises(AccessError):
            self.sender.with_company(second).action_check_byon()
        self.admin.company_ids = [(4, second.id)]
        other = self.sender.with_user(self.admin).with_company(second)
        with self.assertRaises(AccessError):
            other.write({'byon_flow_id': False})
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            other.unlink()
        self.api.assert_not_called()


@tagged('post_install', '-at_install')
class TestWhatsAppRouteHttp(PatcherCase, HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from nacl.signing import SigningKey
        cls.key = SigningKey.generate()
        settings = cls.env['connect.settings'].sudo()
        settings.set_param('telnyx_auto_sync', False)
        settings.set_param('telnyx_api_key', 'whatsapp-test-key')
        settings.set_param('telnyx_public_key', base64.b64encode(bytes(cls.key.verify_key)).decode())
        config = cls.env['ir.config_parameter'].sudo()
        config.set_param('connect.api_url', 'https://odoo.example.test/')
        config.set_param('connect_telnyx.provisioning_binding', settings._telnyx_installation_key())
        cls.sender = route_fixture(cls.env)
        with patch.object(type(settings), '_telnyx_api_request', side_effect=inventory):
            cls.sender.action_check_byon()

    def post_form(self, endpoint, data, *, unsigned=False, more=''):
        body = (urlencode(data) + more).encode()
        timestamp = str(int(time.time()))
        headers = {'Content-Type': 'application/x-www-form-urlencoded'}
        if not unsigned:
            signature = self.key.sign(timestamp.encode() + b'|' + body).signature
            headers.update({'telnyx-timestamp': timestamp, 'telnyx-signature-ed25519': base64.b64encode(signature).decode()})
        result = self.url_open('/telnyx/webhook/whatsapp/' + endpoint, data=body, headers=headers)
        self.assertEqual(result.status_code, 200)
        return result.text

    def test_signed_forms_and_completion(self):
        params = event('wa-http')
        self.assertEqual(self.sender.byon_status, 'active')
        self.assertIn('Reject', self.post_form('voice', params, unsigned=True))
        self.assertIn('Reject', self.post_form('voice', params, more='&To=%2B442079460145'))
        self.assertIn('Reject', self.post_form('voice', dict(params, ConnectionId='000')))
        self.assertFalse(self.env['connect.channel'].search_count([('sid', '=', 'wa-http')]))
        self.assertIn('Gather', self.post_form('voice', params))
        self.assertIn('Hangup', self.post_form('voice', params))
        end = dict(params, CallStatus='completed', CallDuration='17')
        self.post_form('status', end, unsigned=True)
        self.post_form('status', dict(end, To=CUSTOMER))
        self.env.cache.invalidate()
        leg = self.env['connect.channel'].search([('sid', '=', 'wa-http')]).ensure_one()
        self.assertEqual(leg.status, 'ringing')
        self.post_form('status', end)
        self.env.cache.invalidate()
        self.assertEqual(leg.status, 'completed')
        self.assertEqual(leg.duration, 17)
        self.assertEqual((leg.call_type, leg.call.call_type), ('whatsapp', 'whatsapp'))
        self.assertEqual(leg.call.telnyx_wa_kind, 'inbound')
        self.assertEqual(leg.call.routing_company_id, self.env.company)
