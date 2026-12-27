from odoo.addons.connect.compat import has_access
from datetime import timedelta
import base64
import json
import time
from unittest.mock import patch

from lxml import html
from psycopg2.errors import SerializationFailure

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import HttpCase, tagged
from odoo.tests.common import new_test_user

from .common import OrderCase


DENIED = {'ok': False, 'error': 'order_unavailable'}


@tagged('post_install', '-at_install')
class TestTelnyxOrderStatus(OrderCase):

    def _missed_dial(self, call, root, duration=0):
        call.telnyx_call_sid = root.sid
        call._on_telnyx_call_status({
            'CallSid': root.sid + '-missed', 'ParentCallSid': root.sid,
            'Direction': 'outbound-dial', 'CallStatus': 'no-answer', 'CallDuration': duration,
            'From': call.caller, 'To': 'sip:employee@example.test'})
        self.assertEqual(call.status, 'no-answer')
        self.assertEqual(root.status, 'in-progress')

    def test_unanswered_dial_preserves_only_the_original_live_order_request(self):
        self._missed_dial(self.call, self.leg)
        self.assertTrue(self.lookup()['ok'])
        self.assertEqual(self.approve(), 'approved')
        # A later duration correction must not reset approval or allow a second read.
        self._missed_dial(self.call, self.leg, 1)
        self.assertEqual(self.check(), {'ok': True, 'order_status': 'confirmed'})
        self._missed_dial(self.call, self.leg, 2)
        self.assertEqual(self.check(), DENIED)
        self.leg.status = 'completed'
        self.assertFalse(self.leg.telnyx_order_check)
        self.assertEqual(self.check(), DENIED)
        self.assertFalse(self.lookup()['ok'])

    def test_unanswered_dial_does_not_hide_a_second_live_caller(self):
        other = self.env['connect.call'].create({
            'caller': self.call.caller, 'called': self.call.called, 'direction': 'incoming',
            'partner': self.partner.id, 'status': 'in-progress', 'telnyx_logged': True,
            'routing_company_id': self.env.company.id, 'telnyx_ai_assistant': self.assistant.id})
        root = self.env['connect.channel'].create({
            'sid': 'other-live-caller', 'call': other.id, 'status': 'in-progress',
            'technical_direction': 'inbound', 'caller': other.caller, 'called': other.called})
        self._missed_dial(other, root)
        self.assertEqual(self.check(), DENIED)
        root.status = 'completed'
        self.assertEqual(self.approve(), 'approved')

    def test_lost_hangup_requires_confirmed_end_before_new_pairing(self):
        self.settings.set_param('telnyx_account_sid', 'shop')
        old = self.env['connect.call'].create({
            'caller': self.call.caller, 'called': self.call.called, 'direction': 'incoming',
            'partner': self.partner.id, 'status': 'in-progress', 'telnyx_logged': True,
            'started_at': fields.Datetime.now() - timedelta(days=1), 'telnyx_call_sid': 'old-shop',
            'routing_company_id': self.env.company.id, 'telnyx_ai_assistant': self.assistant.id})
        self.env['connect.channel'].create({
            'sid': 'old-shop', 'call': old.id, 'status': 'in-progress',
            'technical_direction': 'inbound', 'caller': old.caller, 'called': old.called})
        old._store_voice_state(telnyx_ai_ended_at=fields.Datetime.now())
        ended = {'sid': 'old-shop', 'account_sid': 'shop', 'status': 'completed'}
        with patch.object(type(self.settings), '_telnyx_api_request') as api:
            for change in ({'account_sid': 'wrong'}, {'sid': 'other'}, {'status': 'in-progress'}, {'error': 'bad'}):
                api.return_value = dict(ended, **change)
                self.assertEqual(self.check(), DENIED)
            api.return_value = ended
            self.assertIn('pairing_code', self.check())
            api.assert_called_with('GET', 'texml/Accounts/shop/Calls/old-shop', timeout=3)

    def test_unanswered_dial_does_not_authorize_an_old_sid(self):
        self._missed_dial(self.call, self.leg)
        self.assertEqual(self.approve(), 'approved')
        self.call.telnyx_call_sid = 'replacement-line'
        self.assertEqual(self.check(), DENIED)
        self.assertFalse(self.lookup()['ok'])
        self.assertFalse(self.own._voice_panel())

    def test_answered_child_revokes_approval_before_conversation_end(self):
        self.call.telnyx_call_sid = self.leg.sid
        self.assertEqual(self.approve(), 'approved')
        event = {'CallSid': 'sales-transfer', 'ParentCallSid': self.leg.sid,
                 'Direction': 'outbound-dial', 'CallStatus': 'in-progress',
                 'From': self.call.caller, 'To': 'sip:employee@example.test'}
        for _ in range(2):
            self.call._on_telnyx_call_status(event)
            self.assertEqual(self.leg.status, 'in-progress')
            self.assertFalse(self.call.telnyx_ai_ended_at)
            self.assertEqual(self.leg.telnyx_order_check, {'state': 'blocked'})
            self.assertFalse(self.own._voice_panel())
            self.assertEqual(self.check(), DENIED)
            self.assertFalse(self.lookup()['ok'])

    def test_other_login_for_same_buyer_cannot_control_approval(self):
        other = self.env['res.users'].with_context(no_reset_password=True).create({
            'login': 'another-buyer-login', 'partner_id': self.partner.id,
            'group_ids' if 'group_ids' in self.portal._fields else 'groups_id': [(6, 0, self.env.ref('base.group_portal').ids)]})
        self.assertEqual(self.approve(), 'approved')
        self.assertFalse(self.order.with_user(other)._voice_panel())
        self.assertEqual(self.own._voice_panel()['state'], 'approved')

    def test_customer_selects_one_order_and_one_read(self):
        self.assertFalse(self.own._voice_panel())
        first = self.check()
        self.assertEqual(first['error'], 'portal_confirmation_required')
        self.assertRegex(first['pairing_code'], r'^[0-9]{6}$')
        self.assertEqual(first['expires_in_seconds'], 180)
        self.assertEqual(self.check()['pairing_code'], first['pairing_code'])
        panel = self.own._voice_panel()
        self.assertEqual(panel['state'], 'waiting')
        self.assertFalse(panel['delivery'])
        self.assertTrue(panel['binding'])
        self.assertEqual(self.approve(), 'approved')
        self.assertEqual(self.own._voice_panel()['state'], 'approved')
        self.assertEqual(self.check(), {'ok': True, 'order_status': 'confirmed'})
        self.assertEqual(self.check(), DENIED)
        self.assertFalse(self.own._voice_panel())
        self.assertEqual(self.leg.telnyx_order_check, {'state': 'used'})

    def test_order_state_is_live_and_a_different_order_cannot_replace_it(self):
        other = self.order.copy()
        other.state = 'sale'
        self.assertEqual(self.approve(), 'approved')
        self.assertFalse(other.with_user(self.portal)._voice_panel())
        self.assertEqual(other.with_user(self.portal)._voice_decide('revoke', None), 'unavailable')
        self.order.state = 'cancel'
        self.assertEqual(self.check(), {'ok': True, 'order_status': 'cancelled'})

    def test_end_of_assistant_conversation_blocks_approved_live_leg(self):
        self.assertEqual(self.approve(), 'approved')
        self.call._store_voice_state(telnyx_ai_ended_at=fields.Datetime.now())
        self.assertEqual(self.leg.telnyx_order_check, {'state': 'blocked'})
        self.assertFalse(self.own._voice_panel())
        self.assertEqual(self.check(), DENIED)
        self.assertFalse(self.lookup()['ok'])

    def test_replaced_root_leg_revokes_approval(self):
        self.call.telnyx_call_sid = self.leg.sid
        self.assertEqual(self.approve(), 'approved')
        self.call.telnyx_call_sid = 'v3:replacement'
        self.assertEqual(self.leg.telnyx_order_check, {'state': 'blocked'})
        self.assertFalse(self.lookup()['ok'])
        self.assertEqual(self.check(), DENIED)
        self.call.telnyx_call_sid = self.leg.sid
        self.assertEqual(self.check(), DENIED)

    def test_decline_revoke_and_no_retry(self):
        self.assertEqual(self.approve(), 'approved')
        self.assertEqual(self.own._voice_decide('revoke', None), 'revoked')
        self.assertEqual(self.check(), DENIED)
        self.assertFalse(self.own._voice_panel())

    def test_wrong_code_lockout_does_not_refresh_on_tool_retry(self):
        first = self.check()
        wrong = '000000' if first['pairing_code'] != '000000' else '000001'
        binding = self.own._voice_panel()['binding']
        for expected in ('incorrect', 'incorrect', 'locked'):
            self.assertEqual(self.check()['pairing_code'], first['pairing_code'])
            self.assertEqual(self.own._voice_decide('approve', wrong, binding), expected)
        self.assertEqual(self.own._voice_decide('approve', first['pairing_code'], binding), 'unavailable')
        self.assertEqual(self.check(), DENIED)
        self.assertEqual(self.leg.telnyx_order_check, {'state': 'locked'})

    def test_expiry_blocks_access_before_and_after_cleanup(self):
        self.assertEqual(self.approve(), 'approved')
        self.leg._store_order_check(self.leg.telnyx_order_check, fields.Datetime.now() - timedelta(seconds=1))
        self.assertFalse(self.own._voice_panel())
        self.assertEqual(self.check(), DENIED)
        self.leg._gc_order_pairings()
        self.assertFalse(self.leg.telnyx_order_until)
        self.assertEqual(self.check(), DENIED)
        self.leg.status = 'completed'
        self.assertFalse(self.leg.telnyx_order_check)

    def test_no_arguments_or_automatic_portal_read(self):
        for args in (None, [], {'id': self.order.id}, {'partner_id': self.partner.id}, {'code': '012345'}):
            self.assertEqual(self.assistant._execute_tool('check_order_status', args, self.leg.sid), DENIED)
        self.assertFalse(self.leg.telnyx_order_check)
        self.assertEqual(self.assistant._execute_tool('check_order_status', {}, 'someone-else'), DENIED)
        self.assistant.order_status_enabled = False
        self.assertEqual(self.check(), DENIED)
        self.assertNotIn('check_order_status', self.assistant._effective_instructions())
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.assistant.write({'sales_company_id': False, 'catalog_enabled': False,
                                  'order_status_enabled': True})

    def test_staff_and_sibling_contact_cannot_authorize(self):
        peer = new_test_user(self.env, login='tnx-order-peer', groups='base.group_portal', email=False)
        peer.partner_id.parent_id = self.partner
        code = self.check()['pairing_code']
        for user in (peer, self.env.ref('base.user_admin'), self.env.ref('base.public_user')):
            order = self.order.with_user(user)
            self.assertFalse(order._voice_panel())
            self.assertEqual(order._voice_decide('approve', code, self.own._voice_panel()['binding']), 'unavailable')
        self.assertFalse(self.order._voice_panel())
        self.assertEqual(self.leg.telnyx_order_check['mistakes'], 0)

    def test_duplicate_contact_or_parallel_call(self):
        duplicate = self.env['res.partner'].create({
            'name': 'Different contact', 'phone': self.partner.phone, 'country_id': self.partner.country_id.id})
        self.assertEqual(self.check(), DENIED)
        duplicate.phone = False
        self.assertEqual(self.approve(), 'approved')
        self.env['connect.call'].create({
            'caller': self.call.caller, 'called': self.call.called, 'direction': 'incoming',
            'partner': self.partner.id, 'status': 'in-progress', 'telnyx_logged': True,
        })
        self.assertEqual(self.check(), DENIED)

    def test_withdraw_consent_even_with_parallel_call(self):
        self.assertEqual(self.approve(), 'approved')
        second = self.env['connect.call'].create({
            'caller': self.call.caller, 'called': self.call.called, 'direction': 'incoming',
            'partner': self.partner.id, 'status': 'in-progress', 'telnyx_logged': True})
        self.assertEqual(self.own._voice_decide('revoke', None), 'revoked')
        second.status = 'completed'
        self.assertEqual(self.check(), DENIED)

    def test_portal_rule_rechecked_after_approval(self):
        self.assertEqual(self.approve(), 'approved')
        self.env['ir.rule'].create({
            'name': 'Withdraw access to the selected order',
            'model_id': self.env['ir.model']._get_id('sale.order'),
            'domain_force': "[('id', '!=', %s)] if user.id == %s else []" % (self.order.id, self.portal.id),
        })
        self.assertFalse(has_access(self.own, 'read'))
        self.assertFalse(self.own._voice_panel())
        self.assertEqual(self.check(), DENIED)

    def test_permission_lost_before_speaking(self):
        self.assertEqual(self.approve(), 'approved')
        self.portal.active = False
        self.assertEqual(self.check(), DENIED)
        self.portal.active = True
        self.assertEqual(self.check(), DENIED)

    def test_phone_temporarily_missing_can_still_revoke(self):
        self.assertEqual(self.approve(), 'approved')
        self.partner.phone = False
        self.assertEqual(self.own._voice_panel()['state'], 'approved')
        self.assertEqual(self.own._voice_decide('revoke', ''), 'revoked')
        self.partner.phone = self.leg.caller
        self.assertEqual(self.check(), DENIED)

    def test_number_reassignment_blocks_approved_order(self):
        self.assertEqual(self.approve(), 'approved')
        self.partner.phone = False
        replacement = self.env['res.partner'].create({
            'name': 'New number owner', 'phone': self.leg.caller, 'country_id': self.partner.country_id.id})
        self.assertEqual(self.assistant._strict_partner_match(self.leg.caller, self.env.company), (replacement, 1))
        self.assertEqual(self.call.partner, self.partner)
        self.assertEqual(self.own._voice_panel()['state'], 'approved')
        self.assertEqual(self.check(), DENIED)
        self.assertEqual(self.leg.telnyx_order_check, {'state': 'blocked'})

    def test_reassignment_withdraws_permission(self):
        self.assertEqual(self.approve(), 'approved')
        self.order.partner_id = self.env['res.partner'].create({'name': 'Another buyer'})
        self.assertEqual(self.check(), DENIED)

    def test_transfer_and_status_end_clear_pending_data(self):
        self.assertEqual(self.approve(), 'approved')
        self.call.answered_user = self.env.user
        self.call.answered_user = False
        self.assertEqual(self.check(), DENIED)
        self.call.status = 'completed'
        self.assertFalse(self.leg.telnyx_order_check)
        self.assertFalse(self.leg.telnyx_order_until)

    def test_pairing_state_is_not_writable_over_rpc(self):
        with self.assertRaises(AccessError):
            self.leg.with_context(sales_pairing=True).write({'telnyx_order_check': {'state': 'approved'}})
        with self.assertRaises(AccessError):
            self.leg.with_context(default_telnyx_order_check={'state': 'approved'}).create({'sid': 'rogue'})


@tagged('post_install', '-at_install')
class TestTelnyxOrderPortal(OrderCase, HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from nacl.signing import SigningKey
        cls.key = SigningKey.generate()
        cls.settings.telnyx_public_key = base64.b64encode(bytes(cls.key.verify_key)).decode()

    def _tool(self, name='check_order_status', payload=None, authenticated=True):
        body = json.dumps(payload or {}).encode()
        timestamp = str(int(time.time()))
        signature = self.key.sign(timestamp.encode() + b'|' + body).signature
        headers = {'Content-Type': 'application/json', 'x-telnyx-call-control-id': self.leg.sid,
                   'telnyx-timestamp': timestamp, 'telnyx-signature-ed25519': base64.b64encode(signature).decode()}
        if authenticated:
            headers['X-Odoo-Telnyx-Token'] = self.assistant.tool_token
        return self.url_open('/telnyx/webhook/assistant/%s/tool/%s' % (self.assistant.id, name),
                             headers=headers, data=body)

    def test_tool_token_and_authenticated_approval_over_http(self):
        self.assertEqual(self._tool(authenticated=False).status_code, 403)
        self.assertEqual(self._tool('lookup_catalog_product', {'reference': 'CH-42'}).json()['price'], 88.75)
        code = self._tool().json()['pairing_code']
        path = '/my/orders/%d' % self.order.id
        self.authenticate(self.portal.login, 'synthetic-order-client')
        page = self.url_open(path)
        self.assertEqual(page.status_code, 200)
        root = html.fromstring(page.content)
        self.assertFalse(root.xpath('//*[@id="voice-pairing"]/@value'))
        csrf = root.xpath('//*[@id="voice-status"]//input[@name="csrf_token"]/@value')[0]
        binding = root.xpath('//*[@id="voice-status"]//input[@name="binding"]/@value')[0]
        body = {'csrf_token': csrf, 'decision': 'approve', 'pairing_code': code, 'binding': binding}
        refused = self.url_open(path + '/voice-status', data=body)
        self.assertIn('Confirm that you want', refused.text)
        self.assertEqual(self._tool().json()['pairing_code'], code)
        stale = self.url_open(path + '/voice-status', data=dict(body, binding='stale', allow='yes'))
        self.assertIn('This request is no longer available', stale.text)
        self.assertEqual(self._tool().json()['pairing_code'], code)
        approved = self.url_open(path + '/voice-status', data=dict(body, allow='yes'))
        self.assertIn('Withdraw permission', approved.text)
        self.assertEqual(self._tool().json(), {'ok': True, 'order_status': 'confirmed'})
        self.assertEqual(self._tool().json(), DENIED)
        self.assertNotIn('id="voice-status"', self.url_open(path).text)

    def test_portal_withdrawal_survives_an_overlapping_inbound_call(self):
        code = self._tool().json()['pairing_code']
        path = '/my/orders/%d' % self.order.id
        self.authenticate(self.portal.login, 'synthetic-order-client')

        def form(page):
            return {node.get('name'): node.get('value') for node in html.fromstring(page.content).xpath(
                '//*[@id="voice-status"]//input[@type="hidden"]')}

        approved = self.url_open(path + '/voice-status', allow_redirects=False, data={
            **form(self.url_open(path)), 'decision': 'approve', 'pairing_code': code, 'allow': 'yes'})
        self.assertEqual(approved.status_code, 303)
        second = self.env['connect.call'].create({
            'caller': self.call.caller, 'called': self.call.called, 'direction': 'incoming',
            'partner': self.partner.id, 'status': 'in-progress', 'telnyx_logged': True})
        self.assertIn('Withdraw permission', self.url_open(path).text)
        page = self.url_open(path)
        self.assertIn('Withdraw permission', page.text)
        result = self.url_open(path + '/voice-status', data={**form(page), 'decision': 'revoke'})
        self.assertIn('You withdrew permission', result.text)
        second.status = 'completed'
        self.assertEqual(self._tool().json(), DENIED)

    def test_signed_in_non_owner_cannot_reuse_form_for_another_order(self):
        code = self._tool().json()['pairing_code']
        stranger = self.env['res.partner'].create({'name': 'Different customer'})
        other = self.order.copy({'partner_id': stranger.id})
        other.state = 'sale'
        self.authenticate(self.portal.login, 'synthetic-order-client')
        page = self.url_open('/my/orders/%d' % self.order.id)
        csrf = html.fromstring(page.content).xpath('//*[@id="voice-status"]//input[@name="csrf_token"]/@value')[0]
        result = self.url_open('/my/orders/%d/voice-status' % other.id, allow_redirects=False, data={
            'csrf_token': csrf, 'allow': 'yes', 'decision': 'approve', 'pairing_code': code,
            'access_token': other._portal_ensure_token()})
        self.assertEqual(result.status_code, 404)
        self.assertEqual(self._tool().json()['pairing_code'], code)
        binding = self.own._voice_panel()['binding']
        self.assertEqual(self.own._voice_decide('approve', code, binding), 'approved')

    def test_competing_http_request_never_reveals_database_errors(self):
        self.assertEqual(self.approve(), 'approved')
        with patch.object(type(self.leg), '_consult_lock', side_effect=SerializationFailure('internal detail')):
            response = self._tool()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), DENIED)
        self.assertEqual(self._tool().json(), {'ok': True, 'order_status': 'confirmed'})

    def test_access_token_alone_does_not_authorize_speech(self):
        code = self._tool().json()['pairing_code']
        token = self.order._portal_ensure_token()
        path = '/my/orders/%d' % self.order.id
        shared = self.url_open(path + '?access_token=' + token)
        self.assertEqual(shared.status_code, 200)
        self.assertNotIn('id="voice-status"', shared.text)
        refused = self.url_open(path + '/voice-status', allow_redirects=False, data={
            'decision': 'approve', 'pairing_code': code, 'access_token': token, 'allow': 'yes'})
        self.assertNotEqual(refused.status_code, 200)
        self.assertEqual(self._tool().json()['pairing_code'], code)
