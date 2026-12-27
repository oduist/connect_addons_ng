import base64
import json
from datetime import timedelta
import re
import time
from unittest.mock import patch
from urllib.parse import urlencode
from xml.etree import ElementTree as ET

from nacl.signing import SigningKey

from odoo import fields, tools
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.http.session import SESSION_ROTATION_INTERVAL, session_store
from odoo.tests import HttpCase, new_test_user, tagged

from odoo.addons.connect.system_parameters import set_system_param
from odoo.addons.connect_telnyx.models.number_order import INTERNAL
from odoo.addons.connect_telnyx.tests.common import TelnyxTestCommon
from odoo.addons.connect_telnyx.wizard.account_change import TelnyxAccountChange

from ..models.session import VISITOR


ACCOUNT = 'guest-account'
CONNECTION = '451230000'
TICKET = 'c' * 48
GUEST = 'sip:guest-A@sip.telnyx.com'


def configure(env, public_key):
    settings = env['connect.settings'].sudo()
    settings.set_param('telnyx_auto_sync', False)
    settings.set_param('telnyx_api_key', 'website-test-key')
    settings.set_param('telnyx_public_key', public_key)
    settings.set_param('telnyx_account_sid', ACCOUNT)
    settings.set_param('telnyx_verify_requests', True)
    settings.set_param('telnyx_website_connection', CONNECTION)
    set_system_param(env, 'connect.api_url', 'https://odoo.example.test/')
    set_system_param(env, 'connect_telnyx.provisioning_binding', settings._telnyx_installation_key())
    numbers = env['connect.telnyx.number'].sudo()
    app = numbers.get_number_app(create_if_missing=False)
    if not app:
        app = numbers.with_context(install_mode=True).get_number_app()
    app.sid = '987654321'
    site = env.ref('base.default_website', raise_if_not_found=False) or env.ref('website.default_website')
    numbers.with_context(active_test=False).search([('website_ids', 'in', site.ids)]).write({
        'website_ids': [(3, site.id)]})
    flow = env['connect.telnyx.callflow'].create({'name': 'Visitors'})
    # A configured demo site can already use one of the fictional 555 numbers.
    candidates = [f'+120255501{index:02d}' for index in range(29, 100)]
    used = set(numbers.search([('phone_number', 'in', candidates)]).mapped('phone_number'))
    phone = next(n for n in candidates if n not in used)
    number = numbers.create({
        'phone_number': phone, 'sid': 'did-visitor', 'destination': 'callflow',
        'callflow': flow.id, 'routing_company_id': site.company_id.id, 'website_ids': [(4, site.id)]})
    return settings, site, number


@tagged('post_install', '-at_install')
class TestWebsiteCalls(TelnyxTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings, cls.site, cls.number = configure(cls.env, base64.b64encode(b'a' * 32).decode())
        cls.sessions = cls.env['connect.telnyx.website.session']
        cls.guest = cls.sessions._reserve(cls.site, cls.number, 'browser', 'address', TICKET)
        cls.employee = new_test_user(cls.env, login='visitor_operator', groups='base.group_user,connect.group_user')

    def test_company_publication_and_access(self):
        self.assertEqual(self.site._telnyx_route(), self.number)
        for user in [self.employee, self.env.ref('base.public_user')]:
            with self.assertRaises(AccessError):
                self.guest.with_user(user).read(['ticket'])
            with self.assertRaises(AccessError):
                self.number.with_user(user).write({'website_ids': [(5, 0, 0)]})
        with self.assertRaises(AccessError):
            self.settings.search([], limit=1).with_user(self.employee).action_setup_website_calls()
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.number.copy({'phone_number': '+12025550128', 'website_ids': [(4, self.site.id)]})
        other = self.env['res.company'].create({'name': 'Other website company'})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.number.routing_company_id = other
        self.number.action_pause_inbound()
        self.assertFalse(self.site._telnyx_route())

    def test_only_confirmed_release_frees_the_site(self):
        self.number.action_pause_inbound()
        self.assertIn(self.site, self.number.website_ids)
        self.number.with_context(telnyx_order_internal=INTERNAL, skip_telnyx_sync=True).write({
            'active': False, 'released_at': fields.Datetime.now(), 'inbound_paused': True})
        self.assertFalse(self.number.website_ids)
        replacement = self.number.copy({
            'sid': 'replacement-visitor', 'phone_number': self.number.phone_number, 'active': True,
            'routing_company_id': self.site.company_id.id, 'website_ids': [(4, self.site.id)]})
        self.assertEqual(self.site._telnyx_route(), replacement)

    def test_account_change_forgets_only_the_local_guest_connection(self):
        settings = self.settings.search([], limit=1)
        self.assertEqual(settings.telnyx_website_connection, CONNECTION)
        with patch.object(TelnyxAccountChange, '_telnyx_reset_bindings') as reset, \
                patch.object(type(settings), '_telnyx_api_request') as api:
            settings._telnyx_reset_bindings()
            reset.assert_called_once()
            api.assert_not_called()
        self.assertFalse(self.settings.get_param('telnyx_website_connection'))

    def test_account_change_is_not_blocked_by_guests_of_an_unreachable_account(self):
        settings = self.settings.search([], limit=1)
        self.guest.write({'credential_id': 'unreachable', 'connection': CONNECTION})

        def reset(_settings):
            self.number.unlink()

        with patch.object(TelnyxAccountChange, '_telnyx_reset_bindings', autospec=True, side_effect=reset), \
                patch.object(type(settings), '_telnyx_api_request') as api:
            settings._telnyx_reset_bindings()
            api.assert_not_called()
        self.assertFalse(self.number.exists())
        self.assertFalse(self.guest.exists())

    def test_unverified_new_connection_is_kept_for_the_next_check(self):
        settings = self.settings.search([], limit=1)
        settings.telnyx_website_connection = False
        with patch.object(type(settings), '_telnyx_require_admin'), \
                patch.object(type(settings), '_telnyx_api_request',
                             side_effect=[{'data': {'id': '451230009'}}, UserError('Timeout')]) as api:
            action = settings.action_setup_website_calls()
            self.assertEqual(action['params']['type'], 'warning')
            self.assertEqual(settings.telnyx_website_connection, '451230009')
            api.side_effect = UserError('Timeout')
            with self.assertRaises(UserError):
                settings.action_setup_website_calls()
        self.assertEqual([c.args[0] for c in api.call_args_list], ['POST', 'GET', 'GET'])

    def test_blind_transfer_keeps_visitor_identity_on_the_employee_phone(self):
        target = self._create_web_phone_user('website_transfer')
        call = self.env['connect.call'].create({
            'caller': VISITOR, 'called': self.number.phone_number, 'telnyx_website_id': self.site.id,
            'telnyx_call_sid': 'v3:visitor-transfer', 'telnyx_logged': True, 'status': 'in-progress',
            'direction': 'incoming', 'called_users': [(4, self.employee.id)]})
        operator_call = call.with_user(self.employee)
        self.assertTrue(operator_call.telnyx_website_visitor)
        self.assertFalse(operator_call._get_contact_number())
        call.telnyx_website_id = False
        self.assertTrue(operator_call.telnyx_website_visitor)
        parent = self.env['connect.channel'].create({
            'sid': call.telnyx_call_sid, 'call': call.id, 'caller': call.caller,
            # Telnyx reports the direction of the API-created parent on both legs.
            'called': call.called, 'status': 'in-progress', 'technical_direction': 'outbound-api'})
        child = self.env['connect.channel'].create({
            'sid': 'v3:website-operator', 'call': call.id, 'parent_channel': parent.id,
            'caller': call.caller, 'status': 'in-progress', 'technical_direction': 'outbound-api'})
        with patch.object(type(target), '_telnyx_registration_status', return_value={'registered': True}), \
                patch.object(type(self.settings), '_telnyx_api_request', return_value={'sid': parent.sid}) as send:
            child._replace_leg(parent, child._telnyx_transfer_dial(target))
        dial = ET.fromstring(send.call_args.kwargs['payload']['Texml']).find('Dial')
        self.assertEqual(dial.get('callerId'), call.called)
        self.assertEqual(dial.get('fromDisplayName'), VISITOR)
        self.assertIn('X-From=Website%20visitor', dial.findtext('Sip'))

    def test_ringing_notification_names_the_visitor_not_our_number(self):
        call = self.env['connect.call'].create({
            'caller': VISITOR, 'called': self.number.phone_number, 'telnyx_website_id': self.site.id,
            'telnyx_logged': True, 'direction': 'incoming'})
        leg = self.env['connect.channel'].create({
            'sid': 'v3:website-ringing', 'call': call.id, 'called_user': self.employee.id,
            'caller': self.number.phone_number})
        with patch.object(type(self.env['bus.bus']), '_sendone') as send:
            leg.telnyx_connect_notify()
        message = send.call_args.args[-1]['message']
        self.assertIn(VISITOR, message)
        self.assertNotIn(self.number.phone_number, message)

    def test_ordinary_flow_callbacks_keep_their_payload(self):
        for request in [{'Digits': '1'}, {'CallSid': 'unrelated', 'From': self.number.phone_number}]:
            self.assertIs(self.sessions._route_callback(request), request)

    def test_guest_sessions_are_admin_only_in_active_companies(self):
        other = self.env['res.company'].create({'name': 'Second administration'})
        admin = new_test_user(
            self.env, login='visitor_admin', groups='base.group_user,connect.group_admin',
            company_id=self.site.company_id.id, company_ids=[(6, 0, [self.site.company_id.id, other.id])])
        guest = self.guest.with_user(admin).with_context(allowed_company_ids=[self.site.company_id.id])
        for operation in ('read', 'create', 'write', 'unlink'):
            self.assertTrue(guest.has_access(operation))
            for user in (self.employee, self.env.ref('connect.user_connect_webhook'), self.env.ref('base.public_user')):
                self.assertFalse(self.guest.with_user(user).has_access(operation))
        self.assertFalse(guest.with_context(allowed_company_ids=[other.id]).has_access('read'))

    def test_widget_only_displays_a_custom_logo(self):
        self.site.logo = self.site._default_logo()
        self.assertFalse(self.site.telnyx_call_has_logo)
        with tools.file_open('connect_telnyx_website/static/description/icon.png', 'rb') as icon:
            self.site.logo = tools.BinaryBytes(icon.read())
        self.assertTrue(self.site.telnyx_call_has_logo)
        self.site.logo = False
        self.assertFalse(self.site.telnyx_call_has_logo)

    def test_isolation_and_throttle(self):
        self.assertNotEqual(self.guest.ticket, TICKET)
        # The shared session can already be older than the three-second
        # window by the time the full suite reaches this test.
        with patch.object(fields.Datetime, 'now', return_value=self.guest.create_date + timedelta(seconds=1)):
            self.assertFalse(self.sessions._reserve(self.site, self.number, 'browser', 'other', 'd' * 48))
        with patch.object(fields.Datetime, 'now', return_value=self.guest.create_date + timedelta(seconds=4)):
            self.assertTrue(self.sessions._reserve(self.site, self.number, 'browser', 'other', 'd' * 48))
        self.assertFalse(self.sessions._find(self.site, 'different', TICKET))
        self.assertEqual(self.sessions._find(self.site, 'browser', TICKET), self.guest)
        other = self.env['website'].create({'name': 'Second site'})
        self.assertFalse(other._telnyx_route())
        self.assertFalse(self.sessions._find(other, 'browser', TICKET))
        with patch.object(fields.Datetime, 'now', return_value=self.guest.create_date + timedelta(seconds=5)):
            for index in range(7):
                self.assertTrue(self.sessions._reserve(self.site, self.number, str(index), 'address', str(index)))
            self.assertFalse(self.sessions._reserve(self.site, self.number, 'another', 'address', 'other'))

    def test_ambiguous_inbound_number_is_not_published(self):
        # Simulate a legacy conflict that predates the active route constraint.
        with patch.object(type(self.number), 'search_count', return_value=0):
            self.number.copy({'phone_number': self.number.phone_number, 'sid': 'ambiguous-did'})
        self.assertFalse(self.site._telnyx_route())
        self.assertEqual(self.sessions._open(self.site, 'browser', 'address'), {'error': 'unavailable'})

    def test_fail_closed_before_provisioning(self):
        safe = {'id': CONNECTION, 'active': True, 'sip_uri_calling_preference': 'unrestricted',
                'outbound': {'call_parking_enabled': True}}
        for changes in [{'active': False}, {'id': '123'}, {'outbound': {}},
                        {'webhook_event_url': 'https://example.test'},
                        {'outbound': {'call_parking_enabled': True, 'outbound_voice_profile_id': '1'}}]:
            with patch.object(type(self.settings), '_telnyx_api_request',
                              return_value={'data': dict(safe, **changes)}) as api:
                with self.assertRaises(UserError):
                    self.guest._issue()
                api.assert_called_once_with('GET', 'credential_connections/' + CONNECTION, timeout=5)

    def test_connection_and_invite_reject_contradictory_success(self):
        safe = {'id': CONNECTION, 'active': True, 'sip_uri_calling_preference': 'unrestricted',
                'outbound': {'call_parking_enabled': True}}
        for index, nested in enumerate((False, True)):
            def failed(data):
                errors = {'errors': [{'code': 'invalid'}]}
                return {'data': dict(data, **errors)} if nested else {'data': data, **errors}
            with patch.object(type(self.settings), '_telnyx_api_request', return_value=failed(safe)) as api:
                with self.assertRaises(UserError):
                    self.guest._issue()
                api.assert_called_once()
                guest = self.guest.copy({'ticket': 'error-%d' % index, 'connection': CONNECTION,
                                         'sip_username': 'guest-A'})
                api.return_value = failed({'sid': 'v3:guest'})
                self.assertEqual(guest._invite(), {'error': 'unavailable'})
                self.assertFalse(guest.sid)

    def test_guest_expiry_must_match_requested_instant(self):
        now = self.guest.create_date
        valid = {'id': 'guest-1', 'sip_username': 'visitor', 'resource_id': 'connection:' + CONNECTION}
        with patch.object(type(self.settings), '_check_guest_connection', return_value=CONNECTION), \
                patch.object(type(self.settings), '_telnyx_api_request') as api, \
                patch.object(fields.Datetime, 'now', return_value=now):
            for value in (None, 'invalid', (now + timedelta(days=1)).isoformat() + 'Z'):
                api.return_value = {'data': dict(valid, expires_at=value)}
                self.assertFalse(self.guest._issue())
                self.assertEqual(self.guest.credential_id, 'guest-1')
            expiry = (now + timedelta(hours=1, minutes=10)).isoformat() + '+01:00'
            api.return_value = {'data': dict(valid, expires_at=expiry)}
            self.assertEqual(self.guest._issue(), 'guest-1')

    def test_guest_missing_hangup_checks_line_then_missing_credential(self):
        call = self.env['connect.call'].create({
            'caller': self.number.phone_number, 'called': GUEST, 'status': 'in-progress',
            'direction': 'incoming', 'telnyx_logged': True, 'telnyx_call_sid': 'guest-leg'})
        self.env['connect.channel'].create({
            'sid': 'guest-leg', 'call': call.id, 'caller': call.caller, 'called': call.called,
            'status': 'in-progress', 'technical_direction': 'outbound-api'})
        self.guest.write({'credential_id': 'guest-123', 'connection': CONNECTION,
                          'sid': 'guest-leg', 'call_id': call.id})
        ended = {'sid': 'guest-leg', 'account_sid': ACCOUNT, 'status': 'completed'}
        with patch.object(fields.Datetime, 'now', return_value=call.started_at + timedelta(days=1)), \
                patch.object(type(self.settings), '_telnyx_api_request') as api:
            api.side_effect = [dict(ended, status='in-progress'), None, ended, None]
            for _ in range(2):
                self.guest._remove_expired_credentials()
                self.assertEqual(self.guest.credential_id, 'guest-123')
            self.guest._remove_expired_credentials()
            self.assertFalse(self.guest.credential_id)
            self.assertEqual([c.args[0] for c in api.call_args_list], ['GET'] * 4)
            api.assert_called_with('GET', 'telephony_credentials/guest-123', timeout=4, allow_missing=True)

    def test_expired_credential_cleanup_checks_ownership(self):
        guest = self.guest
        guest.write({'credential_id': 'case-123', 'connection': CONNECTION, 'sip_username': 'guest-A'})
        valid = {'name': 'Website call ' + 'c' * 16, 'resource_id': 'connection:' + CONNECTION,
                 'expired': True, 'sip_username': 'guest-A', 'id': 'case-123'}
        with patch.object(type(self.settings), '_telnyx_api_request') as api:
            guest._remove_expired_credentials()
            api.assert_not_called()
            with patch.object(fields.Datetime, 'now', return_value=guest.create_date + timedelta(minutes=15)):
                for change in [{'name': 'employee'}, {'resource_id': 'connection:other'}, {'expired': False},
                               {'sip_username': 'other'}, {'id': 'other'}]:
                    api.return_value = {'data': dict(valid, **change)}
                    guest._remove_expired_credentials()
                    api.assert_called_once_with('GET', 'telephony_credentials/case-123', timeout=4, allow_missing=True)
                    api.reset_mock()
                api.side_effect = [{'data': valid}, {'data': {'id': 'other'}}]
                guest._remove_expired_credentials()
                self.assertEqual(guest.credential_id, 'case-123')
                api.side_effect = None
                api.return_value = {'data': valid}
                guest._remove_expired_credentials()
                api.assert_called_with('DELETE', 'telephony_credentials/case-123', timeout=4)
                self.assertFalse(guest.credential_id)

    def test_cleanup_uses_issued_connection_only_within_the_same_installation(self):
        now = self.guest.create_date
        data = {'id': 'old-guest', 'sip_username': 'visitor', 'resource_id': 'connection:' + CONNECTION,
                'expires_at': (now + timedelta(minutes=10)).isoformat() + 'Z'}
        with patch.object(type(self.settings), '_check_guest_connection', return_value=CONNECTION), \
                patch.object(type(self.settings), '_telnyx_api_request', return_value={'data': data}) as api, \
                patch.object(fields.Datetime, 'now', return_value=now):
            self.assertEqual(self.guest._issue(), 'old-guest')
            name = api.call_args.kwargs['payload']['name']
        self.assertEqual(self.guest.installation, self.settings._telnyx_installation_key())
        self.guest.installation = 'old-verified-binding'
        self.settings._telnyx_rotate_pending('old-verified-binding', self.settings._telnyx_installation_key())
        self.assertEqual(self.guest.installation, self.settings._telnyx_installation_key())
        self.settings.set_param('telnyx_website_connection', '451230001')
        foreign = self.guest.copy({'ticket': 'other-account', 'connection': CONNECTION,
                                   'credential_id': 'foreign', 'sip_username': 'visitor',
                                   'installation': 'previous-account'})
        expired = dict(data, name=name, expired=True)
        with patch.object(type(self.settings), '_telnyx_api_request') as api, \
                patch.object(fields.Datetime, 'now', return_value=now + timedelta(minutes=15)):
            api.return_value = {'data': dict(expired, resource_id='connection:451230001')}
            self.sessions._remove_expired_credentials()
            api.assert_called_once_with('GET', 'telephony_credentials/old-guest', timeout=4, allow_missing=True)
            self.assertTrue(self.guest.credential_id)
            api.reset_mock()
            api.return_value = {'data': expired}
            self.sessions._remove_expired_credentials()
            self.assertEqual(api.call_count, 2)
            api.assert_called_with('DELETE', 'telephony_credentials/old-guest', timeout=4)
            self.assertFalse(self.guest.credential_id)
            self.assertEqual(foreign.credential_id, 'foreign')

    def test_cleanup_rotates_and_retains_unresolved_references(self):
        guests = self.sessions.browse()
        for index in range(31):
            guests |= self.guest.copy({'ticket': str(index), 'connection': CONNECTION,
                                       'credential_id': 'case-%s' % index, 'sip_username': 'guest-A'})

        def check(method, path, **kwargs):
            self.assertEqual(method, 'GET')
            if path.endswith('/case-0'):
                raise UserError('Temporary failure')
            if path.endswith('/case-30'):
                return None
            return {'data': {'expired': False}}

        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=check), \
                patch.object(fields.Datetime, 'now', return_value=self.guest.create_date + timedelta(days=2)):
            guests._remove_expired_credentials()
            self.assertTrue(guests[-1].credential_id)
            guests._expire_guests()
            self.assertEqual(len(guests.exists()), 31)
            guests._remove_expired_credentials()
            self.assertFalse(guests[-1].credential_id)
            self.assertTrue(all(guests[:-1].mapped('credential_id')))

    def test_callback_prefix(self):
        for suffix in ('', '/odoo', '/odoo/'):
            base = 'https://odoo.example.test' + suffix
            set_system_param(self.env, 'connect.api_url', base)
            self.settings.invalidate_model(['api_url'])
            set_system_param(self.env, 'connect_telnyx.provisioning_binding', self.settings._telnyx_installation_key())
            guest = self.guest.copy({'ticket': 'prefix', 'connection': CONNECTION, 'sip_username': 'guest-A'})
            with patch.object(type(self.settings), '_telnyx_api_request', return_value={'sid': 'v3:guest'}) as api:
                guest._invite()
                payload = api.call_args.kwargs['payload']
                root = base.rstrip('/') + '/telnyx/webhook/website/'
                self.assertEqual(payload['Url'], root + 'voice')
                self.assertEqual(payload['StatusCallback'], root + 'status')

    def test_invite_cannot_reuse_call(self):
        self.guest.write({'connection': CONNECTION, 'sip_username': 'guest-A'})
        second = self.guest.copy({'ticket': 'different', 'connection': CONNECTION, 'sip_username': 'guest-B'})
        with patch.object(type(self.settings), '_telnyx_api_request', return_value={'sid': 'v3:guest'}):
            self.assertIn('invite', self.guest._invite())
            self.assertEqual(second._invite(), {'error': 'unavailable'})
        self.assertFalse(second.sid)
        self.assertEqual(self.sessions.search([('sid', '=', 'v3:guest')]), self.guest)

    def test_number_removal_must_keep_cleanup_reference(self):
        self.guest.credential_id = 'pending'
        with self.assertRaises(UserError), self.env.cr.savepoint():
            self.number.unlink()
        self.assertEqual(self.guest.credential_id, 'pending')
        self.guest.credential_id = False
        self.number.unlink()
        self.assertFalse(self.guest.exists())

    def test_website_removal_must_keep_cleanup_reference(self):
        other = self.env['website'].create({'name': 'Temporary site'})
        guest = self.guest.copy({'ticket': 'temporary', 'website_id': other.id, 'credential_id': 'pending'})
        with self.assertRaises(UserError), self.env.cr.savepoint():
            other.unlink()
        self.assertEqual(guest.credential_id, 'pending')
        guest.credential_id = False
        other.unlink()
        self.assertTrue(self.site.exists())

    def test_single_use_and_fixed_destination(self):
        self.guest.write({'connection': CONNECTION, 'sip_username': 'guest-A'})
        with patch.object(type(self.settings), '_telnyx_api_request', return_value={'sid': 'v3:guest'}) as api:
            result = self.guest._invite()
            self.assertEqual(self.guest._invite(), {'error': 'expired'})
            api.assert_called_once()
            payload = api.call_args.kwargs['payload']
            self.assertEqual(payload['From'], self.number.phone_number)
            self.assertEqual(payload['To'], GUEST + '?X-Connect-Website=' + result['invite'])
            self.assertEqual(payload['Url'], 'https://odoo.example.test/telnyx/webhook/website/voice')
            self.assertEqual(self.guest.sid, 'v3:guest')

    def test_stale_route_and_timeouts(self):
        self.guest.write({'connection': CONNECTION, 'sip_username': 'guest-A'})
        with patch.object(type(self.settings), '_telnyx_api_request') as api:
            with patch.object(fields.Datetime, 'now', return_value=self.guest.create_date + timedelta(seconds=95)):
                self.assertEqual(self.guest._invite(), {'error': 'expired'})
            self.number.website_ids = False
            self.assertEqual(self.guest._invite(), {'error': 'expired'})
            api.assert_not_called()


@tagged('post_install', '-at_install')
class TestWebsiteCallHTTP(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.key = SigningKey.generate()
        cls.settings, cls.site, cls.number = configure(cls.env, base64.b64encode(bytes(cls.key.verify_key)).decode())
        cls.guest = cls.env['connect.telnyx.website.session']._reserve(
            cls.site, cls.number, 'browser', 'address', TICKET)
        cls.guest.write({'connection': CONNECTION, 'sip_username': 'guest-A', 'started': True, 'sid': 'v3:guest'})
        cls.phone = cls.number.phone_number
        cls.params = {'AccountSid': ACCOUNT, 'CallSid': cls.guest.sid, 'Direction': 'outbound-api',
                      'CallStatus': 'in-progress', 'From': cls.phone, 'To': GUEST}

    def fake_telnyx(self, method, path, **kwargs):
        if path == 'credential_connections/' + CONNECTION:
            return {'data': {'id': CONNECTION, 'active': True, 'sip_uri_calling_preference': 'unrestricted',
                             'outbound': {'call_parking_enabled': True}}}
        if path == 'telephony_credentials':
            payload = kwargs['payload']
            self.assertEqual(payload['connection_id'], CONNECTION)
            return {'data': {'resource_id': 'connection:' + CONNECTION, 'expires_at': payload['expires_at'],
                             'sip_username': 'guest-B', 'id': 'browser-session'}}
        self.assertEqual(path, 'texml/Accounts/' + ACCOUNT + '/Calls')
        self.assertTrue(kwargs['payload']['To'].startswith('sip:guest-B@sip.telnyx.com?'))
        return {'sid': 'v3:visitor-B'}

    def test_public_page_session_and_invitation(self):
        page = self.url_open('/contactus')
        self.assertIn('data-number="' + self.phone + '"', page.text)
        csrf = re.search(r"""csrf_token:\s*['"]([^'"]+)""", page.text).group(1)

        def post(action, **data):
            return self.url_open('/telnyx/website/' + action, data=dict(data, csrf_token=csrf))

        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=self.fake_telnyx) as api, \
                patch.object(type(self.settings), 'get_telnyx_client') as client:
            client.return_value.telephony_credentials.create_token.return_value = 'browser-login'
            self.assertEqual(post('session', number=self.phone).status_code, 400)
            self.assertEqual(post('invite', ticket=TICKET).json(), {'error': 'expired'})
            api.assert_not_called()
            response = post('session')
            self.assertIn('no-store', response.headers['Cache-Control'])
            guest = response.json()
            self.assertEqual(set(guest), {'ticket', 'token'})
            self.assertEqual(guest['token'], 'browser-login')
            self.assertEqual(post('invite', ticket=guest['ticket'], To=self.phone).status_code, 400)
            self.assertEqual(set(post('invite', ticket=guest['ticket']).json()), {'invite'})
            self.assertEqual(post('invite', ticket=guest['ticket']).json(), {'error': 'expired'})
            self.assertEqual(post('state', ticket=guest['ticket']).json(), {'state': 'connecting'})
            self.assertEqual(api.call_count, 3)

    def test_cached_public_pages_follow_the_number(self):
        shown = 'data-number="' + self.phone + '"'
        self.assertIn(shown, self.url_open('/contactus').text)
        self.number.action_pause_inbound()
        self.assertNotIn(shown, self.url_open('/contactus').text)
        self.number.action_resume_inbound()
        self.assertIn(shown, self.url_open('/contactus').text)
        self.number.website_ids = False
        self.assertNotIn(shown, self.url_open('/contactus').text)
        self.number.website_ids = self.site
        self.assertIn(shown, self.url_open('/contactus').text)
        self.number.unlink()
        self.assertNotIn(shown, self.url_open('/contactus').text)

    def test_signed_in_session_rotation_keeps_the_invitation(self):
        new_test_user(self.env, 'website-rotation', groups='base.group_portal', password='website-rotation')
        self.authenticate('website-rotation', 'website-rotation')
        page = self.url_open('/contactus')
        csrf = re.search(r"""csrf_token:\s*['"]([^'"]+)""", page.text).group(1)
        session = session_store().get(self.session.sid)
        session['create_time'] -= SESSION_ROTATION_INTERVAL
        session_store().save(session)
        with patch.object(type(self.settings), '_telnyx_api_request', side_effect=self.fake_telnyx), \
                patch.object(type(self.settings), 'get_telnyx_client') as client:
            client.return_value.telephony_credentials.create_token.return_value = 'browser-login'
            response = self.url_open('/telnyx/website/session', data={'csrf_token': csrf})
            rotated = response.cookies['session_id']
            self.assertNotEqual(rotated, self.session.sid)
            self.assertEqual(self.opener.cookies['session_id'], rotated)
            result = self.url_open('/telnyx/website/invite', data={
                'ticket': response.json()['ticket'], 'csrf_token': csrf}).json()
            self.assertEqual(set(result), {'invite'})

    def hook(self, kind, data, signed=True, extra='', url=None):
        body = (urlencode(data) + extra).encode()
        headers = {'Content-Type': 'application/x-www-form-urlencoded'}
        if signed:
            stamp = str(int(time.time()))
            signature = self.key.sign(stamp.encode() + b'|' + body).signature
            headers.update({'telnyx-timestamp': stamp, 'telnyx-signature-ed25519': base64.b64encode(signature).decode()})
        result = self.url_open(url or '/telnyx/webhook/website/' + kind, data=body, headers=headers)
        self.assertEqual(result.status_code, 200)
        return result.text

    def test_unsigned_mismatched_and_replayed_forms(self):
        self.assertIn('Hangup', self.hook('voice', self.params, signed=False))
        self.assertIn('Hangup', self.hook('voice', self.params, extra='&From=123'))
        for key in ('AccountSid', 'CallSid', 'From', 'To', 'Direction', 'ParentCallSid'):
            self.assertIn('Hangup', self.hook('voice', dict(self.params, **{key: 'wrong'})))
        self.env.invalidate_all()
        self.assertFalse(self.guest.call_id)
        self.hook('status', self.params)
        self.hook('voice', self.params)
        self.assertIn('Hangup', self.hook('voice', self.params))
        self.env.invalidate_all()
        call = self.guest.call_id
        self.assertTrue(self.guest.routed)
        self.assertEqual((call.caller, call.called, call.direction), (VISITOR, self.phone, 'incoming'))
        self.assertEqual(call.routing_company_id, self.site.company_id)
        self.assertEqual(call.telnyx_website_id, self.site)
        self.assertFalse(call.partner)
        self.assertNotIn('default_phone', call.create_partner_button()['context'])
        self.assertEqual(len(call.channels), 1)
        self.number.website_ids = False
        end = dict(self.params, CallStatus='completed', CallDuration='23')
        self.hook('status', end)
        self.hook('status', end)
        self.env.invalidate_all()
        self.assertEqual((call.status, call.duration), ('completed', 23))
        self.assertEqual(self.env['connect.call'].search([('telnyx_call_sid', '=', 'v3:guest')]), call)
        with self.assertRaises(UserError):
            call.redial()

    def test_assistant_events_reach_the_visitor_call(self):
        created = dict(self.params, CallStatus='conversation_created', ConversationId='visitor-conversation')
        self.hook('status', created)
        self.env.invalidate_all()
        self.assertFalse(self.guest.call_id)
        self.hook('voice', self.params)
        self.hook('status', created)
        ended = dict(created, CallStatus='conversation_ended', Reason='greeting_error',
                     Messages='[{"role": "user", "content": "Private question"}]')
        self.hook('status', dict(ended, AccountSid='wrong'))
        self.env.invalidate_all()
        call = self.guest.call_id
        self.assertEqual(call.telnyx_ai_conversation_id, 'visitor-conversation')
        self.assertFalse(call.telnyx_ai_ended_at)
        status = call.status
        self.hook('status', ended)
        self.env.invalidate_all()
        self.assertTrue(call.telnyx_ai_ended_at)
        self.assertEqual((call.error_code, call.status), ('greeting_error', status))
        self.assertEqual(len(call.channels), 1)

    def test_visitor_stays_anonymous_when_the_site_link_is_cleared(self):
        self.hook('voice', self.params)
        self.env.invalidate_all()
        call = self.guest.call_id
        self.assertFalse(call._get_contact_number())
        call.telnyx_website_id = False
        self.assertFalse(call._get_contact_number())
        self.assertNotIn('default_phone', call.create_partner_button()['context'])
        self.assertFalse(call.get_widget_calls([('id', '=', call.id)])[0]['has_contact_number'])
        with self.assertRaises(UserError):
            call.redial()

    def test_signed_call_requires_verification_and_live_route(self):
        self.settings.set_param('telnyx_verify_requests', False)
        self.assertIn('Hangup', self.hook('voice', self.params))
        self.settings.set_param('telnyx_verify_requests', True)
        self.number.action_pause_inbound()
        self.assertIn('Hangup', self.hook('voice', self.params))
        self.env.invalidate_all()
        self.assertFalse(self.guest.call_id)
        self.assertFalse(self.guest.routed)

    def test_website_call_uses_the_numbers_closed_route(self):
        schedule = self.env['connect.schedule'].create({
            'name': 'Reception', 'calendar_id': self.site.company_id.resource_calendar_id.id,
        })
        self.number.write({'schedule_id': schedule.id, 'closed_message': 'Reception is closed.'})
        with patch.object(type(schedule), 'get_status', return_value={'available': False}):
            xml = ET.fromstring(self.hook('voice', self.params))
        self.assertIn('Reception is closed.', ''.join(xml.itertext()))
        self.assertIsNotNone(xml.find('Hangup'))
        self.assertIsNone(xml.find('Dial'))
        self.env.invalidate_all()
        self.assertEqual(self.guest.call_id.telnyx_hours_state, 'closed')
        self.assertEqual(self.guest.call_id.telnyx_hours_point, 'number')

    def test_queue_and_device_identity(self):
        employee = self.env['connect.user'].with_context(no_telnyx_create=True).create({
            'user': new_test_user(self.env, login='website_call_agent').id,
            'telnyx_domain': self.env['connect.telnyx.domain'].with_context(no_telnyx_create=True).create({
                'friendly_name': 'Website test agent', 'subdomain': 'web-guest',
                'sid': 'worker-connection', 'application': self.number.get_number_app().id}).id,
            'telnyx_client_enabled': True, 'telnyx_client_username': 'employee-test'})
        group = self.env['connect.telnyx.ring_group'].create({
            'name': 'Visitors', 'members': [(0, 0, {'employee': employee.id})]})
        queue = self.env['connect.telnyx.queue'].create({'name': 'Web', 'ring_group': group.id})
        self.number.write({'destination': 'queue', 'queue': queue.id})
        with patch.object(type(employee), '_telnyx_registration_status', return_value={'registered': True}):
            xml = ET.fromstring(self.hook('voice', self.params))
        dial = xml.find('Dial')
        self.assertIsNotNone(dial)
        self.assertEqual(dial.get('callerId'), self.phone)
        self.assertEqual(dial.get('fromDisplayName'), VISITOR)
        self.assertIn('X-From=Website%20visitor', dial.find('Sip').text)
        self.env.invalidate_all()
        self.assertEqual(self.guest.call_id.telnyx_queue_id, queue)
        self.assertEqual(self.guest._state(), {'state': 'waiting'})
        self.guest.call_id.telnyx_queue_state = 'timeout'
        self.assertEqual(self.guest._state(), {'state': 'no-answer'})

    def test_published_ai_gather_accepts_only_the_signed_guest_origin(self):
        flow = self.number.callflow
        graph = [
            {'id': 'start', 'type': 'start', 'exits': {'next': 'intake'}},
            {'id': 'intake', 'type': 'ai_gather', 'prompt': 'Order number?', 'retain': True,
             'answers': [{'name': 'order', 'type': 'string', 'description': 'Order number'}],
             'exits': {'collected': 'end', 'incomplete': 'end'}},
            {'id': 'end', 'type': 'hangup', 'exits': {}},
        ]
        state = flow.designer_save(graph, {}, flow.designer_revision)
        flow.designer_publish(state['revision'])
        self.assertIn('<AIGather', self.hook('voice', self.params))
        self.env.invalidate_all()
        call = self.guest.call_id
        token = call.telnyx_flow_cursor['token']
        url = f'/telnyx/webhook/flow/{token}'
        result = base64.b64encode(b'{"status":"valid","result":{"order":"AB01"}}').decode()
        params = dict(self.params, Status='valid', Base64Result=result)
        self.hook('', params, signed=False, url=url)
        for key in ('AccountSid', 'CallSid', 'ParentCallSid', 'From', 'To', 'Caller', 'Called'):
            self.hook('', dict(params, **{key: 'wrong'}), url=url)
        self.env.invalidate_all()
        self.assertFalse(call.telnyx_gather_data)
        self.assertEqual(call.telnyx_flow_cursor['token'], token)
        self.hook('', dict(params, Caller=self.phone, Called=GUEST), url=url)
        self.env.invalidate_all()
        self.assertEqual(call.telnyx_gather_data, {'intake': {'order': 'AB01'}})

    def test_ivr_restores_visitor_for_next_route(self):
        flow = self.number.callflow
        flow.write({'gather_input': True, 'gather_input_type': 'dtmf', 'prompt_message': 'Press 3.'})
        self.assertIn('Gather', self.hook('voice', self.params))
        self.env.invalidate_all()
        self.assertEqual(self.guest._state(), {'state': 'active'})
        with patch.object(type(flow), '_finish_menu', return_value='<Response><Hangup/></Response>') as finish:
            self.hook('', dict(self.params, Digits='9', Caller=self.phone),
                      url=f'/telnyx/webhook/callflow/{flow.id}/gather?attempt={flow.gather_attempts}')
            finish.assert_called_once()
            routed = finish.call_args.args[0]
            self.assertEqual((routed['From'], routed['Caller'], routed['To']), (VISITOR, VISITOR, self.phone))

    def _desk(self):
        user = new_test_user(self.env, login='desk-manager', groups='base.group_user,connect.group_user')
        employee = self.env['connect.user'].create({'user': user.id, 'telnyx_external_transfer': True})
        assistant = self.env['connect.telnyx.ai_assistant'].create({
            'name': 'Staff', 'sid': 'desk-assistant', 'receptionist_mode': 'employee', 'transfer_enabled': False,
            'employee_company_id': self.site.company_id.id, 'employee_login': 'website',
            'employee_ids': [(4, employee.id)]})
        self.number.desk_assistant_id = assistant
        pin = employee.action_issue_desk_pin()['params']['message']
        self.assertRegex(pin, r'^[0-9]{8}$')
        self.assertNotEqual(employee.desk_digest, pin)
        return employee, assistant, pin

    def test_staff_pin_page_and_public_isolation(self):
        self.assertEqual(self.url_open('/telnyx/sales-desk').status_code, 404)
        employee, assistant, pin = self._desk()
        with self.assertRaises(AccessError):
            employee.with_user(employee.user).action_issue_desk_pin()
        with self.assertRaises(AccessError):
            employee.with_user(employee.user).read(['desk_digest'])
        page = self.url_open('/telnyx/sales-desk')
        self.assertIn('Who should I call next?', page.text)
        self.assertNotIn(pin, page.text)
        csrf = re.search(r"""csrf_token:\s*['"]([^'"]+)""", page.text).group(1)
        with patch.object(type(self.settings), '_telnyx_api_request') as provider:
            url = '/telnyx/website/desk'
            data = {'pin': pin, 'csrf_token': csrf}
            for key in ('phone', 'employee', 'ticket', 'assistant'):
                self.assertEqual(self.url_open(url, data=dict(data, **{key: '1'})).status_code, 400)
            self.assertEqual(self.url_open('/telnyx/website/session', data=data).status_code, 400)
            wrong = '00000000' if pin != '00000000' else '11111111'
            self.assertEqual(self.url_open(url, data=dict(data, pin=wrong)).json(), {'error': 'invalid_pin'})
            provider.assert_not_called()
        self.assertNotIn('AIAssistant', self.hook('voice', self.params))
        self.env.invalidate_all()
        call = self.guest.call_id
        self.assertFalse(call.telnyx_ai_assistant)
        call.telnyx_ai_assistant = assistant
        self.assertFalse(assistant._employee_dispatch('get_employee_session', {}, self.guest.sid)['ok'])

    def test_connect_admin_without_system_rights_manages_pins(self):
        employee, assistant, pin = self._desk()
        company = self.site.company_id
        admin = new_test_user(self.env, login='desk-admin', groups='base.group_user,connect.group_admin',
                              company_id=company.id, company_ids=[(6, 0, company.ids)])
        self.assertFalse(admin.has_group('base.group_system'))
        managed = employee.with_user(admin)
        replacement = managed.action_issue_desk_pin()['params']['message']
        self.assertEqual(self.guest._desk_sign_in(pin), 'invalid_pin')
        self.assertIsNone(self.guest._desk_sign_in(replacement))
        managed.action_revoke_desk_pin()
        self.assertFalse(managed.desk_enabled)

    def test_archiving_employee_revokes_desk_pin(self):
        employee, assistant, pin = self._desk()
        self.assertIsNone(self.guest._desk_sign_in(pin))
        employee.active = False
        self.assertFalse(employee.desk_enabled)
        self.assertFalse(self.guest._desk_authorized())

    def test_desk_prevents_reuse_on_a_new_account_or_route(self):
        employee, assistant, pin = self._desk()
        self.assertIsNone(self.guest._desk_sign_in(pin))
        self.assertTrue(self.guest._desk_authorized())
        employee.write({'user': employee.user.id, 'telnyx_external_transfer': False})
        self.assertTrue(employee.desk_enabled)
        self.assertTrue(self.guest._desk_authorized())
        self.guest.browser = 'changed'
        self.assertFalse(self.guest._desk_authorized())
        self.guest.browser = 'browser'
        assistant.employee_ids = False
        self.assertFalse(self.guest._desk_authorized())
        assistant.employee_ids = employee
        self.assertTrue(self.guest._desk_authorized())
        replacement = new_test_user(self.env, login='desk-replacement', groups='base.group_user,connect.group_user')
        employee.user = replacement
        self.assertFalse(employee.desk_enabled)
        self.assertFalse(self.guest._desk_authorized())
        self.assertIn('Hangup', self.hook('voice', self.params))

    def test_staff_revocation_and_binding(self):
        employee, assistant, pin = self._desk()
        self.assertIsNone(self.guest._desk_sign_in(pin))
        self.assertIn('desk-assistant', self.hook('voice', self.params))
        self.env.invalidate_all()
        call = self.guest.call_id
        self.assertEqual(call.caller, VISITOR)
        self.assertFalse(call.partner)

        def status():
            return assistant._employee_dispatch('get_employee_session', {}, self.guest.sid)
        self.assertTrue(status()['authenticated'])
        self.assertNotIn(pin, call.telnyx_employee_audit)
        self.assertFalse(assistant._employee_dispatch('request_employee_verification', {}, self.guest.sid)['ok'])
        self.assertFalse(assistant._employee_dispatch('verify_employee_code', {'code': pin}, self.guest.sid)['ok'])
        self.assertNotIn('request_employee_verification', str(assistant._remote_payload()['tools']))
        self.number.desk_assistant_id = False
        self.assertFalse(status()['ok'])
        self.number.desk_assistant_id = assistant
        self.assertTrue(status()['ok'])
        employee.action_revoke_desk_pin()
        self.assertFalse(status()['ok'])
        self.assertFalse(employee.desk_enabled)
        employee.action_issue_desk_pin()
        self.assertFalse(status()['ok'])
        self.assertFalse(self.guest._desk_authorized())

    def test_pin_rate_limit_across_browsers(self):
        employee, assistant, pin = self._desk()
        for i in range(5):
            attempt = self.guest.copy({'browser': str(i), 'ticket': str(i)})
            self.assertEqual(attempt._desk_sign_in('invalid'), 'invalid_pin')
        self.assertEqual(self.guest._desk_sign_in(pin), 'rate')
        self.assertFalse(self.guest.desk_proof)

    def test_staff_signed_website_to_confirmed_quotation_dial(self):
        self._desk_dial({}, {'ok': True, 'status': 'dial_requested'})

    def test_sales_desk_provider_error_consumes_confirmation(self):
        self._desk_dial({'errors': [{'code': 'rejected'}]}, {'ok': False, 'error': 'transfer_unconfirmed'})

    def _desk_dial(self, dial_response, expected):
        if 'employee_quotes' not in self.env['connect.telnyx.ai_assistant']._fields:
            self.skipTest('Optional Telnyx Sales bridge is not installed')
        employee, assistant, pin = self._desk()
        group = self.env.ref('sales_team.group_sale_salesman')
        employee.user.write({'group_ids' if 'group_ids' in employee.user._fields else 'groups_id': [(4, group.id)]})
        assistant.write({'employee_quotes': True, 'employee_quote_calls': True, 'employee_quote_email': True})
        self.assertNotIn('send_quotation', str(assistant._employee_tools()))
        customer = self.env['res.partner'].create({
            'name': 'Desk buyer', 'phone': '+12025550114', 'country_id': self.env.ref('base.us').id})
        order = self.env['sale.order'].create({'partner_id': customer.id, 'user_id': employee.user.id})
        order.state = 'sent'
        order.copy({'user_id': self.env.user.id, 'state': 'sent'})
        caller = self.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+12025550113', 'friendly_name': 'Sales Desk'})
        employee.telnyx_outgoing_callerid = caller
        page = self.url_open('/telnyx/sales-desk')
        csrf = re.search(r"""csrf_token:\s*['"]([^'"]+)""", page.text).group(1)
        with patch.object(type(self.guest), '_issue', autospec=True) as issue, \
                patch.object(type(self.settings), 'get_telnyx_client') as client, \
                patch.object(type(self.settings), '_telnyx_api_request', return_value={'sid': 'v3:desk'}) as api:
            def register(guest):
                guest.write({'connection': CONNECTION, 'sip_username': 'guest-A'})
                return 'desk-credential'
            issue.side_effect = register
            client.return_value.telephony_credentials.create_token.return_value = 'browser-login'
            session = self.url_open('/telnyx/website/desk', data={'pin': pin, 'csrf_token': csrf}).json()
            self.assertEqual(set(session), {'ticket', 'token'})
            invite = self.url_open('/telnyx/website/invite', data={
                'ticket': session['ticket'], 'csrf_token': csrf}).json()
            self.assertIn('invite', invite)
            self.assertNotIn(pin, str(api.call_args))
        self.assertIn('desk-assistant', self.hook('voice', dict(self.params, CallSid='v3:desk')))
        self.env.invalidate_all()

        def webhook(path, args):
            body = json.dumps(args).encode()
            stamp = str(int(time.time()))
            signature = self.key.sign(stamp.encode() + b'|' + body).signature
            headers = {'Content-Type': 'application/json', 'x-telnyx-call-control-id': 'v3:desk',
                       'telnyx-timestamp': stamp, 'telnyx-signature-ed25519': base64.b64encode(signature).decode(),
                       'X-Odoo-Telnyx-Token': assistant.tool_token}
            return self.url_open(f'/telnyx/webhook/assistant/{assistant.id}/{path}', data=body, headers=headers)

        def tool(name, **args):
            return webhook('tool/' + name, args).json()

        with patch.object(type(self.settings), '_telnyx_api_request', return_value={}) as api:
            response = webhook('variables', {'data': {'payload': {
                'assistant_id': assistant.sid, 'call_control_id': 'v3:desk', 'conversation_id': 'desk-conversation'}}})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()['dynamic_variables'], {
                'odoo_initial_greeting': 'Welcome to your Odoo sales assistant. How can I help?'})
            self.assertTrue(tool('get_employee_session')['authenticated'])
            result = tool('list_pending_quotations', minimum_days=None, sort=None)
            self.assertEqual([q['reference'] for q in result['quotations']], [order.name])
            selection = {'selection': result['selection'], 'position': 1}
            self.assertFalse(tool('send_quotation', **selection)['ok'])
            self.assertFalse(tool('call_quotation_customer', phone='+12025550115', **selection)['ok'])
            selection['position'] = '1'
            confirmation = tool('call_quotation_customer', confirmation=None, **selection)['confirmation']
            self.assertEqual(tool('call_quotation_customer', confirmation='', **selection)['status'], 'confirm_call')
            api.assert_not_called()
            api.return_value = dial_response
            self.assertEqual(tool('call_quotation_customer', confirmation=confirmation, **selection), expected)
            self.assertFalse(tool('call_quotation_customer', confirmation=confirmation, **selection).get('ok'))
            api.assert_called_once()
            self.assertEqual(api.call_args.args, ('POST', f'texml/Accounts/{ACCOUNT}/Calls/v3%3Adesk'))
            dial = ET.fromstring(api.call_args.kwargs['payload']['Texml']).find('Dial')
            self.assertEqual(dial.findtext('Number'), customer.phone_sanitized)
            self.assertEqual(dial.get('callerId'), caller.number)
        self.env.invalidate_all()
        call = self.env['connect.call']._telnyx_call_for_sid('v3:desk')
        self.assertEqual(call.telnyx_dial_quotation_id, order)
        self.assertTrue(call.telnyx_employee_session['closed'])
