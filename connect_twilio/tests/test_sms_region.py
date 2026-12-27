"""Routes V3 uses US1 for control and regional credentials for sender preflight."""

from urllib.parse import unquote, urlsplit

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from .common import response
from .service_http import ACCOUNT, OTHER, PN, PREFIX, SC, SERVICE, values
from .test_messaging_service import ServiceCommon
from .test_regions import IE_API, IE_NUMBER, IE_SERVICES, KEY, RegionalHTTP

ROUTES = 'routes.twilio.com'
NUMBER_PATH = '/v3/PhoneNumbers/' + IE_NUMBER
SHORT_PATH = '/v3/ShortCodes/IE/44220'
PHONE_API = PREFIX + '/IncomingPhoneNumbers/' + PN + '.json'
SHORT_API = PREFIX + '/SMS/ShortCodes/' + SC + '.json'
CALLBACK = 'https://site.example.org/twilio/webhook/message#e='


class SmsRegionHTTP(RegionalHTTP):
    def __init__(self):
        super().__init__()
        self.config = {
            NUMBER_PATH: dict(phoneNumber=IE_NUMBER, voiceRegion='au1', messagingRegion='us1'),
            SHORT_PATH: dict(shortCode='44220', isoCountryCode='IE', messagingRegion='us1'),
        }
        self.regional = {}
        for region, edge in (('us1', 'ashburn'), ('ie1', 'dublin')):
            for uri, row in ((PHONE_API, self.phone), (SHORT_API, self.short)):
                self.regional[region, uri] = dict(row, sms_url=CALLBACK + edge, sms_method='POST')
        self.pooled = None
        self.fail_after = False
        self.bad_voice = False
        self.routes = []

    def __call__(self, method, url, **kwargs):
        parts = urlsplit(url)
        path, host = unquote(parts.path), parts.hostname
        region = 'ie1' if host in (IE_API, IE_SERVICES) else 'us1'
        body, params = kwargs.get('data') or {}, kwargs.get('params') or {}
        self.calls.append((method, path, body, params))
        self.hosts.append(host)
        expected = (ACCOUNT, 'fixture') if region == 'us1' else (KEY, 'regional')
        self.credentials.append(kwargs.get('auth') == expected)
        if path in self.config:
            assert host == ROUTES
            row = self.config[path]
            if method == 'POST':
                self.routes.append(body)
                row.update(body)
                if self.fail_after:
                    raise TimeoutError('Private request values')
                if self.bad_voice:
                    row['voiceRegion'] = 'us1'
            return response(row)
        if path in (PHONE_API, SHORT_API):
            assert host == (IE_API if region == 'ie1' else 'api.twilio.com')
            row = self.regional[region, path]
            if method == 'POST':
                row.update(values(body))
            return response(row)
        if path == '/v1/Services':
            assert method == 'GET' and params['SenderSidQuery'] in (PN, SC)
            assert host == (IE_SERVICES if region == 'ie1' else 'messaging.twilio.com')
            rows = [{'sid': SERVICE, 'account_sid': ACCOUNT}] if region == self.pooled else []
            return response({'services': rows, 'meta': {'key': 'services', 'next_page_url': None}})
        raise AssertionError((method, path))


@tagged('at_install', '-post_install')
class TestSmsRegion(ServiceCommon):
    http = SmsRegionHTTP

    def setUp(self):
        super().setUp()
        self.number = self.env['connect.twilio.number'].create({
            'phone_number': IE_NUMBER, 'sid': PN, 'twilio_account_sid': ACCOUNT})
        self.settings.write({
            'twilio_route_kind': 'sms_number_region', 'twilio_route_number': self.number.id,
            'twilio_route_sms_step': 'region', 'twilio_route_sms_target': 'ie1',
            'twilio_route_short_sid': SC, 'twilio_route_short_country': self.env.ref('base.ie').id,
            'twilio_sms_ie_key': KEY, 'display_twilio_sms_ie_secret': 'regional',
        })

    def compare(self):
        self.settings.action_twilio_compare_route()
        return self.settings.twilio_route_revision

    def publish(self, digest=None):
        self.settings.with_context(
            twilio_review_revision=digest or self.settings.twilio_route_revision).action_twilio_publish_route()

    def test_move_number_only_with_no_voice_or_service_updates(self):
        self.assertTrue(self.compare())
        self.assertIn('AU1 (unchanged)', self.settings.twilio_route_preview)
        self.assertFalse(self.api.changes)
        self.publish()
        self.assertEqual(self.api.changes, [('POST', NUMBER_PATH, {'messagingRegion': 'ie1'})])
        self.assertEqual(set(self.api.hosts),
                         {ROUTES, IE_API, IE_SERVICES, 'api.twilio.com', 'messaging.twilio.com'})
        self.assertTrue(all(self.api.credentials))
        self.assertFalse(self.settings.twilio_route_revision)
        self.assertFalse(self.compare())
        self.assertEqual(self.settings.twilio_region, 'us1')
        self.assertEqual(self.api.config[NUMBER_PATH]['voiceRegion'], 'au1')

    def test_short_code_and_reverse_change_preserve_country_and_address(self):
        self.settings.twilio_route_kind = 'sms_short_region'
        self.assertTrue(self.compare())
        self.assertIn('IE 44220', self.settings.twilio_route_preview)
        self.publish()
        self.settings.twilio_route_sms_target = 'us1'
        self.assertTrue(self.compare())
        self.publish()
        self.assertEqual(self.api.changes, [('POST', SHORT_PATH, {'messagingRegion': region})
                                            for region in ('ie1', 'us1')])
        self.assertTrue(all(self.api.credentials))

    def test_webhook_preparation_is_separate_and_redacts_previous_url(self):
        old = 'https://private.example.org/delivery?access=private_value'
        self.api.regional['ie1', SHORT_API].update(sms_url=old, sms_method='GET')
        self.settings.twilio_route_kind = 'sms_short_region'
        self.assertFalse(self.compare())
        self.assertIn('Prepare', self.settings.twilio_route_preview)
        self.settings.twilio_route_sms_step = 'webhook'
        self.assertTrue(self.compare())
        self.assertNotIn('private_value', self.settings.twilio_route_preview)
        self.assertIn('private.example.org', self.settings.twilio_route_preview)
        self.publish()
        self.assertEqual(self.api.changes, [('POST', SHORT_API, {'SmsUrl': CALLBACK + 'dublin', 'SmsMethod': 'POST'})])
        self.assertEqual(self.api.hosts[-1], IE_API)
        self.assertFalse(self.api.routes)
        self.settings.twilio_route_sms_step = 'region'
        self.assertTrue(self.compare())

    def test_number_webhook_checks_fallback_and_account(self):
        self.settings.twilio_route_sms_step = 'webhook'
        target = self.api.regional['ie1', PHONE_API]
        target.update(sms_url=None, sms_fallback_url='https://other.example.org')
        with self.assertRaisesRegex(ValidationError, 'fallback'):
            self.compare()
        target.update(sms_fallback_url=None, account_sid=OTHER)
        with self.assertRaisesRegex(ValidationError, 'account'):
            self.compare()
        target.update(account_sid=ACCOUNT)
        self.assertTrue(self.compare())
        self.publish()
        self.assertEqual(self.api.changes, [('POST', PHONE_API, {'SmsUrl': CALLBACK + 'dublin'})])
        self.assertFalse(self.api.routes)

    def test_bound_region_and_credential_lifecycle(self):
        admin = self.settings.with_user(self.manager)
        self.assertEqual(admin.display_twilio_sms_ie_secret, '****')
        self.assertFalse(admin.get_param('twilio_sms_ie_secret'))
        self.assertFalse(self.settings.with_user(self.operator).get_param('twilio_sms_ie_key'))
        self.assertFalse(self.settings.with_user(self.operator).get_param('twilio_sms_ie_secret'))
        with self.assertRaises(AccessError):
            self.settings.with_user(self.operator).action_twilio_compare_route()
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            admin.write({'twilio_sms_ie_key': 'SK' + 'b' * 32, 'display_twilio_sms_ie_secret': '****'})
        self.assertTrue(self.compare())
        self.settings.write({'twilio_region': 'ie1'})
        self.assertFalse(self.settings.twilio_route_revision)
        self.assertEqual(self.settings._twilio_client(ie_sms=True).username, KEY)
        with self.assertRaisesRegex(ValidationError, 'US1'):
            self.compare()
        self.settings.write({'account_sid': OTHER})
        self.assertFalse(self.settings.twilio_sms_ie_key or self.settings.sudo().twilio_sms_ie_secret)
        self.assertFalse(self.api.changes)

    def test_new_account_needs_both_halves_of_the_regional_key(self):
        new_key = 'SK' + 'c' * 32
        with self.assertRaisesRegex(ValidationError, 'together'), self.env.cr.savepoint():
            self.settings.write({'account_sid': OTHER, 'display_twilio_sms_ie_secret': 'new'})
        self.settings.write({'account_sid': OTHER, 'twilio_sms_ie_key': new_key,
                             'display_twilio_sms_ie_secret': 'new'})
        self.assertEqual(self.settings.display_twilio_sms_ie_secret, '****')
        client = self.settings._twilio_client(ie_sms=True, migration=True)
        self.assertEqual((client.account_sid, client.username, client.password), (OTHER, new_key, 'new'))
        self.settings.write({'account_sid': ACCOUNT, 'twilio_sms_ie_key': new_key,
                             'display_twilio_sms_ie_secret': '****'})
        self.assertFalse(self.settings.twilio_sms_ie_key or self.settings.sudo().twilio_sms_ie_secret)
        self.assertFalse(self.api.calls)

    def test_us1_read_only_without_a_second_credential(self):
        self.settings.twilio_sms_ie_key = False
        self.assertFalse(self.compare())
        self.assertIn('Current SMS region · US1', self.settings.twilio_route_preview)
        self.assertEqual(self.api.hosts, ['api.twilio.com', ROUTES])
        self.settings.auth_token = False
        with self.assertRaisesRegex(ValidationError, 'Auth Token'):
            self.compare()
        self.assertFalse(self.api.changes)

    def test_tampered_route_or_short_code_cannot_move(self):
        self.api.config[NUMBER_PATH]['accountSid'] = OTHER
        with self.assertRaisesRegex(UserError, 'another account'):
            self.compare()
        self.settings.twilio_route_kind = 'sms_short_region'
        self.api.config[SHORT_PATH]['isoCountryCode'] = 'GB'
        with self.assertRaisesRegex(UserError, 'another account'):
            self.compare()
        self.settings.twilio_route_short_sid = '../other'
        with self.assertRaisesRegex(ValidationError, 'SC SID'):
            self.compare()
        self.assertFalse(self.api.changes)

    def test_control_plane_mismatch_and_uncertain_response_do_not_repeat(self):
        digest = self.compare()
        self.api.fail_after = True
        with self.assertRaises(UserError) as err:
            self.publish(digest)
        self.assertNotIn('Private request values', str(err.exception))
        self.assertEqual(len(self.api.routes), 1)
        with self.assertRaisesRegex(UserError, 'changed'):
            self.publish(digest)
        self.assertFalse(self.compare())
        self.assertEqual(len(self.api.routes), 1)

    def test_block_when_response_also_changed_voice(self):
        self.api.bad_voice = True
        digest = self.compare()
        with self.assertRaisesRegex(UserError, 'Voice'):
            self.publish(digest)
        self.assertEqual(self.api.routes, [{'messagingRegion': 'ie1'}])

    def test_both_pools_rechecked_before_change(self):
        digest = self.compare()
        for region in ('us1', 'ie1'):
            self.api.pooled = region
            with self.assertRaisesRegex(UserError, 'Messaging Service'):
                self.publish(digest)
        self.api.pooled = None
        self.api.config[NUMBER_PATH]['voiceRegion'] = 'ie1'
        with self.assertRaisesRegex(UserError, 'changed'):
            self.publish(digest)
        self.assertFalse(self.api.changes)

    def test_pending_send_stops_publication(self):
        digest = self.compare()
        self.env['connect.message'].sudo().create({
            'account_sid': ACCOUNT, 'direction': 'outgoing', 'status': 'scheduled',
            'from_number': IE_NUMBER, 'to_number': '+447700900135', 'body': 'Later'})
        with self.assertRaisesRegex(UserError, 'pending'):
            self.publish(digest)
        self.assertFalse(self.api.changes)

    def test_move_requires_explicit_publishing_and_review_identity(self):
        digest = self.compare()
        self.settings.twilio_allow_routing = False
        with self.assertRaisesRegex(UserError, 'Enable routing'):
            self.publish(digest)
        self.settings.twilio_allow_routing = True
        with self.assertRaisesRegex(UserError, 'Preview'):
            self.settings.with_user(self.manager).with_context(
                twilio_review_revision=digest).action_twilio_publish_route()
        self.settings.twilio_route_sms_step = 'webhook'
        self.assertFalse(self.settings.twilio_route_revision)
        with self.assertRaisesRegex(UserError, 'Preview'):
            self.publish(digest)
        self.assertFalse(self.api.changes)

    def test_plus_one_cannot_move_and_no_global_request_from_ie1(self):
        number = self.env['connect.twilio.number'].create({
            'phone_number': '+12025550102', 'sid': 'PN' + '4' * 32, 'twilio_account_sid': ACCOUNT})
        self.settings.twilio_route_number = number.id
        with self.assertRaisesRegex(ValidationError, 'cannot move'):
            self.compare()
        self.settings.twilio_region = 'ie1'
        with self.assertRaisesRegex(ValidationError, 'US1'):
            self.compare()
        self.assertFalse(self.api.calls)

    def test_foreign_account_in_ie1_inventory_cannot_be_submitted(self):
        self.api.regional['ie1', SHORT_API].update(short_code='99999')
        self.settings.twilio_route_kind = 'sms_short_region'
        with self.assertRaisesRegex(ValidationError, 'short code'):
            self.compare()
        self.assertFalse(self.api.changes)
