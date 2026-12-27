"""Catalog and routing against the real Twilio SDK with local HTTP responses."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from odoo.addons.connect.system_parameters import set_system_param
from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form, new_test_user, tagged

from ..models.twilio_api import TwilioTransport, validate_origin
from .common import TwilioTestCommon, fixture_number, response

ACCOUNT = 'AC' + '1' * 32
OTHER = 'AC' + '2' * 32
NUMBER = fixture_number(1)
PREFIX = '/2010-04-01/Accounts/' + ACCOUNT
CALLER = 'PN' + uuid4().hex
SID = 'PN' + uuid4().hex
SENDER = 'XE' + uuid4().hex
CONTENT = 'HX' + uuid4().hex
DOMAIN = 'SD' + uuid4().hex
LIST = 'CL' + uuid4().hex
APP = 'AP' + uuid4().hex
SUBDOMAIN = 'catalog' + uuid4().hex[:12]


class CatalogHTTP:
    def __init__(self):
        self.calls = []
        self.second_error = False
        self.second_page = PREFIX + '/IncomingPhoneNumbers.json?Page=1&PageToken=second&PageSize=50'
        self.number = {'account_sid': ACCOUNT, 'sid': SID, 'phone_number': NUMBER, 'friendly_name': 'Head office',
                       'voice_url': 'https://token@other.example.org/secret?key=hidden', 'voice_method': 'GET',
                       'capabilities': {'voice': True, 'SMS': True}}
        self.next = dict(self.number, sid='PN' + uuid4().hex, phone_number=fixture_number(2))
        self.caller = dict(self.number, sid=CALLER, phone_number=fixture_number(3), friendly_name='External')
        self.sender = {'sid': SENDER, 'sender_id': 'whatsapp:' + NUMBER, 'status': 'ONLINE',
                       'webhook': {'callback_url': 'https://previous.example.org/path?hidden'},
                       'configuration': {'voice_application_sid': APP, 'user_access_token': 'secret'},
                       'profile': {'name': 'Customer service'}, 'properties': {'quality_rating': 'HIGH'}}
        self.content = {'account_sid': ACCOUNT, 'sid': CONTENT, 'friendly_name': 'order_alert', 'language': 'en',
                        'types': {'twilio/text': {'body': 'private template body'}},
                        'date_created': '2025-01-21T11:53:22Z', 'variables': {'1': 'Alice'},
                        'approval_requests': {'status': 'approved', 'category': 'UTILITY', 'rejection_reason': ''}}
        self.sip = {'account_sid': ACCOUNT, 'domain_name': SUBDOMAIN + '.sip.twilio.com', 'sid': DOMAIN}
        self.mapping = {'account_sid': ACCOUNT, 'sid': LIST, 'friendly_name': DOMAIN}
        self.employees = [{'sid': 'CR' + '6' * 32, 'credential_list_sid': LIST,
                           'account_sid': ACCOUNT, 'username': 'connectcatalog'}]
        self.other_domains = []
        self.invite_list = LIST
        self.region = 'au1'
        self.failure = None

    @property
    def changes(self):
        return [(method, path, body) for method, path, body, _ in self.calls if method != 'GET']

    def __call__(self, method, url, **kwargs):
        path = unquote(urlsplit(url).path)
        body, params = kwargs.get('data') or {}, kwargs.get('params') or {}
        self.calls.append((method, path, body, params))
        if self.failure:
            raise self.failure
        if path == PREFIX + '/IncomingPhoneNumbers.json':
            if params.get('PageToken'):
                if self.second_error:
                    return response({'code': 20429, 'message': 'sensitive'}, 429)
                return response({'incoming_phone_numbers': [self.next], 'next_page_uri': None})
            return response({'incoming_phone_numbers': [self.number], 'next_page_uri': self.second_page})
        if path == PREFIX + '/OutgoingCallerIds.json':
            if method == 'POST':
                return response({'account_sid': ACCOUNT, 'phone_number': self.caller['phone_number'],
                                 'validation_code': '987654'})
            return response({'outgoing_caller_ids': [self.caller]})
        if path == PREFIX + '/OutgoingCallerIds/' + CALLER + '.json':
            return response(None, 204) if method == 'DELETE' else response(self.caller)
        if path == PREFIX + '/IncomingPhoneNumbers/' + SID + '.json':
            return response(self.number)
        if path == '/v2/Channels/Senders':
            return response({'senders': [self.sender], 'meta': {'key': 'senders', 'next_page_url': None}})
        if path == '/v2/Channels/Senders/' + SENDER:
            return response(self.sender, 202 if method == 'POST' else 200)
        if path == '/v1/ContentAndApprovals':
            return response({'contents': [self.content], 'meta': {'key': 'contents', 'next_page_url': None}})
        if path == '/v1/Services':
            return response({'services': [], 'meta': {'key': 'services', 'next_page_url': None}})
        if path == '/v1/Content' and method == 'GET':
            return response({'contents': [self.content], 'meta': {'key': 'contents', 'next_page_url': None}})
        if path == '/v1/Content' and method == 'POST':
            return response(self.content, 201)
        if path == '/v1/Content/' + CONTENT + '/ApprovalRequests/whatsapp':
            return response({'status': 'received', 'category': 'UTILITY'}, 201)
        if path == '/v1/Content/' + CONTENT + '/ApprovalRequests':
            return response({'sid': CONTENT, 'account_sid': ACCOUNT, 'whatsapp': {'status': 'approved'}})
        if path == '/v1/Content/' + CONTENT:
            return response(None, 204) if method == 'DELETE' else response(self.content)
        app = {'sid': APP, 'account_sid': ACCOUNT, 'friendly_name': 'Existing'}
        if path == PREFIX + '/Applications.json':
            return response(app, 201) if method == 'POST' else response({'applications': [app]})
        if path == PREFIX + '/Applications/' + APP + '.json':
            return response(None, 204) if method == 'DELETE' else response(app)
        if path == PREFIX + '/Balance.json':
            return response({'account_sid': ACCOUNT, 'balance': '24.38', 'currency': 'EUR'})
        if method == 'DELETE' and path.startswith(PREFIX + '/SIP/'):
            return response(None, 204)
        if path == PREFIX + '/SIP/Domains.json' and method == 'GET':
            return response({'domains': [self.sip] + self.other_domains})
        if path == '/v1/Trunks':
            return response({'trunks': [], 'meta': {'key': 'trunks', 'next_page_url': None}})
        if path == PREFIX + '/SIP/Domains/' + DOMAIN + '.json' or path == PREFIX + '/SIP/Domains.json':
            return response(self.sip, 201 if path.endswith('/Domains.json') else 200)
        if path == PREFIX + '/SIP/CredentialLists/' + LIST + '.json':
            return response(self.mapping)
        if path == PREFIX + '/SIP/CredentialLists.json':
            return response(self.mapping, 201)
        if path.endswith('/IpAccessControlListMappings.json'):
            return response({'contents': []})
        if path.endswith('/CredentialListMappings.json'):
            item = dict(self.mapping, sid=self.invite_list) if '/Calls/' in path else self.mapping
            return response(item, 201) if method == 'POST' else response({'credential_list_mappings': [item]})
        if path.endswith('/Credentials.json'):
            return response(self.employees[0], 201) if method == 'POST' else response({'credentials': self.employees})
        if '/Credentials/' in path:
            if not self.employees:
                return response({'code': 20404, 'message': 'Not found'}, 404)
            return response(self.employees[0])
        if path.startswith(('/v2/PhoneNumbers/', '/v2/SipDomains/')):
            if not self.region:
                return response({'code': 20404, 'message': 'No region'}, 404)
            return response({'account_sid': ACCOUNT, 'voice_region': body.get('VoiceRegion', self.region),
                             'phone_number': NUMBER, 'sip_domain': self.sip['domain_name']})
        raise AssertionError((method, path))


@tagged('at_install', '-post_install')
class TestCatalog(TwilioTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].search([], limit=1)
        cls.settings.write({'account_sid': ACCOUNT, 'auth_token': 'local_auth', 'twilio_auto_sync': True,
                            'twilio_region': 'us1', 'twilio_edge': 'ashburn', 'twilio_catalog_scope': 'all',
                            'twilio_verify_requests': True, 'twilio_allow_routing': False,
                            'twilio_signature_mode': 'token'})
        set_system_param(cls.env, 'connect.api_url', 'https://site.example.org/')
        cls.settings.invalidate_cache(['api_url'])
        cls.numbers = cls.env['connect.twilio.number']
        cls.callers = cls.env['connect.twilio.outgoing_callerid']
        cls.senders = cls.env['connect.whatsapp_sender']
        cls.templates = cls.env['connect.message_content_template']
        cls.domains = cls.env['connect.twilio.domain']
        cls.operator = new_test_user(cls.env, login='catalogoperator', groups='base.group_user,connect.group_user')

    def setUp(self):
        super().setUp()
        self.api = CatalogHTTP()
        self.startPatcher(patch.object(TwilioTransport, 'request', side_effect=self.api))

    def _apply_catalog(self):
        return self.settings.with_context(
            twilio_review_revision=self.settings.twilio_catalog_revision).action_twilio_import_catalog()

    def _apply_route(self):
        return self.settings.with_context(
            twilio_review_revision=self.settings.twilio_route_revision).action_twilio_publish_route()

    def test_sdk_uses_the_account_currency_for_balance(self):
        self.assertEqual(self.settings.get_twilio_balance(), '24.38 EUR')
        self.assertEqual(self.settings.twilio_balance, '24.38 EUR')
        self.assertEqual(self.api.calls[0][:2], ('GET', PREFIX + '/Balance.json'))
        self.assertFalse(self.api.changes)

    def test_balance_is_admin_only_and_never_uses_another_account(self):
        with self.assertRaises(AccessError):
            self.settings.with_user(self.operator).get_twilio_balance()
        self.assertFalse(self.api.calls)
        with patch.object(TwilioTransport, 'request', side_effect=[
                response({'account_sid': OTHER, 'balance': '1.00', 'currency': 'EUR'}),
                response({'code': 20429, 'message': 'sensitive detail'}, 429),
                response({'code': 20404, 'message': 'sensitive detail'}, 404)]):
            with self.assertRaises(ValidationError):
                self.settings.get_twilio_balance()
            with self.assertRaises(UserError) as error:
                self.settings.get_twilio_balance()
            self.assertNotIn('sensitive', str(error.exception))
            self.assertIn('not available', self.settings.get_twilio_balance())
        self.settings.account_sid = OTHER
        self.assertFalse(self.settings.twilio_balance)

    def test_preview_reads_only_one_page_of_each_service(self):
        params = self.settings.action_twilio_preview()['params']
        self.assertEqual(params['type'], 'success', params['message'])
        self.assertIn('Numbers — 1+', params['message'])
        self.assertIn('Messaging Services — 0', params['message'])
        self.assertIn('Content templates — 1', params['message'])
        self.assertFalse(self.api.changes)
        self.assertEqual(len(self.api.calls), 7)
        self.assertTrue(all(int(params['PageSize']) == 50 for _, _, _, params in self.api.calls))
        self.assertFalse(self.numbers.search_count([('sid', '=', SID)]))

    def test_sdk_application_lifecycle_and_form_encoding(self):
        self.settings.twilio_app_filter = 'Existing'
        self.settings.action_twilio_list_apps()
        self.assertIn(APP, self.settings.twilio_app_inventory)
        self.assertEqual(self.api.calls[0][3]['FriendlyName'], 'Existing')
        app = self.env['connect.twilio.twiml'].create({
            'name': 'Customer service', 'twilio_manage_sms': True,
            'twilio_caller_lookup': 'yes', 'twilio_public_connect': 'no'})
        self.assertEqual(app.sid, APP)
        app.name = 'Customer support'
        app.action_twilio_compare()
        app.action_twilio_delete_application()
        self.assertFalse(app.sid)
        create, update, delete = self.api.changes
        path = PREFIX + '/Applications/' + APP + '.json'
        self.assertEqual(create[:2], ('POST', PREFIX + '/Applications.json'))
        self.assertEqual(update[:2], ('POST', path))
        self.assertEqual(delete, ('DELETE', path, {}))
        self.assertEqual(update[2]['FriendlyName'], 'Customer support')
        self.assertEqual(create[2]['StatusCallbackMethod'], 'POST')
        self.assertIn('/twilio/webhook/message_status#', create[2]['MessageStatusCallback'])
        self.assertIn('/twilio/webhook/twiml/%s#' % app.id, create[2]['VoiceUrl'])
        self.assertEqual(str(create[2]['VoiceCallerIdLookup']).lower(), 'true')
        self.assertEqual(str(create[2]['PublicApplicationConnectEnabled']).lower(), 'false')

    def test_same_reviewer_cannot_apply_from_an_obsolete_tab(self):
        self._select_number()
        self.settings.twilio_allow_routing = True
        self.settings.action_twilio_compare_route()
        old_voice = self.settings.with_context(twilio_review_revision=self.settings.twilio_route_revision)
        self.settings.twilio_route_kind = 'sms'
        self.settings.action_twilio_compare_route()
        self.settings.action_twilio_review_catalog()
        old_catalog = self.settings.with_context(twilio_review_revision=self.settings.twilio_catalog_revision)
        self.settings.twilio_catalog_scope = 'content'
        self.settings.action_twilio_review_catalog()
        reads = len(self.api.calls)
        for apply in (old_voice.action_twilio_publish_route, old_catalog.action_twilio_import_catalog,
                      self.settings.action_twilio_publish_route, self.settings.action_twilio_import_catalog):
            with self.assertRaises(UserError):
                apply()
        self.assertEqual(len(self.api.calls), reads)
        self.assertFalse(self.api.changes)

    def test_existing_sender_can_be_linked_after_the_number_is_imported(self):
        self.settings.twilio_catalog_scope = 'senders'
        self.settings.action_twilio_review_catalog()
        self._apply_catalog()
        sender = self.senders.search([('sid', '=', SENDER)])
        self.assertFalse(sender.number_id)
        self.settings.twilio_catalog_scope = 'numbers'
        self.settings.action_twilio_review_catalog()
        self._apply_catalog()
        self.settings.twilio_catalog_scope = 'senders'
        self.settings.action_twilio_review_catalog()
        self.assertIn('Link number', self.settings.twilio_catalog_preview)
        self._apply_catalog()
        self.assertEqual(sender.number_id.sid, SID)
        self.settings.action_twilio_review_catalog()
        self.assertFalse(self.settings.twilio_catalog_revision)
        self.assertFalse(self.api.changes)

    def test_import_reads_every_page_without_writing_to_twilio(self):
        missing = self.numbers.create({'phone_number': fixture_number(4), 'sid': 'PN' + uuid4().hex})
        draft = self.env.ref('connect_twilio.voice_call_request')
        self.settings.sync()
        self.assertIn('Keep local', self.settings.twilio_catalog_preview)
        self.assertNotIn('private template', self.settings.twilio_catalog_preview)
        self.assertNotIn('secret', self.settings.twilio_catalog_preview)
        self.assertFalse(self.numbers.search([('sid', '=', SID)]))
        self.assertEqual(self.api.calls[1][3]['PageToken'], 'second')
        self._apply_catalog()
        self.assertTrue(missing.exists())
        self.assertEqual(len(self.numbers.search([('sid', 'in', [SID, self.api.next['sid']])])), 2)
        self.assertEqual(self.callers.search([('sid', '=', CALLER)]).status, 'validated')
        self.assertFalse(self.callers.search([('sid', '=', CALLER)]).is_default)
        sender = self.senders.search([('sid', '=', SENDER)])
        self.assertEqual(sender.number_id.sid, SID)
        self.assertEqual(sender.twilio_account_sid, ACCOUNT)
        self.assertEqual(sender.profile_name, 'Customer service')
        self.assertFalse(sender.voice_application)
        template = self.templates.search([('sid', '=', CONTENT)])
        self.assertEqual(template.body, 'private template body')
        self.assertEqual(template.status, 'approved')
        self.assertEqual(draft.status, 'unsubmitted')
        self.assertFalse(self.api.changes)
        self.assertFalse(self.settings.twilio_catalog_revision)
        self.settings.action_twilio_review_catalog()
        self.assertFalse(self.settings.twilio_catalog_revision)
        with self.assertRaises(UserError):
            self._apply_catalog()

    def test_second_page_failure_rolls_back_no_import_or_deletion(self):
        old = self.numbers.create({'phone_number': fixture_number(4), 'sid': 'PN' + uuid4().hex})
        self.settings.action_twilio_review_catalog()
        self.api.second_error = True
        with self.assertRaises(UserError) as raised:
            self._apply_catalog()
        self.assertNotIn('sensitive', str(raised.exception))
        self.assertFalse(self.numbers.search([('sid', '=', SID)]))
        self.assertTrue(old.exists())
        self.assertFalse(self.api.changes)
        self.assertEqual(len([c for c in self.api.calls if c[3].get('PageToken')]), 2)

    def test_conflict_ignored_and_local_label(self):
        self.settings.twilio_catalog_scope = 'numbers'
        ignored = self.numbers.create({'phone_number': NUMBER, 'sid': SID, 'is_ignored': True})
        different = self.numbers.create({'phone_number': self.api.next['phone_number'], 'sid': 'PN' + 'a' * 32})
        self.numbers.sync()
        self.assertIn('Ignored', self.settings.twilio_catalog_preview)
        self.assertIn('Conflict', self.settings.twilio_catalog_preview)
        self.assertFalse(self.settings.twilio_catalog_revision)
        self.assertEqual(different.sid, 'PN' + 'a' * 32)
        ignored.write({'is_ignored': False, 'friendly_name': 'My label'})
        self.numbers.sync()
        self._apply_catalog()
        self.assertEqual(ignored.friendly_name, 'My label')
        self.assertFalse(self.api.changes)

    def test_failed_local_change_rolls_back_all_rows(self):
        self.settings.action_twilio_review_catalog()
        with patch.object(type(self.senders), 'create', side_effect=ValidationError('Test rejection')):
            with self.assertRaises(ValidationError):
                self._apply_catalog()
        self.assertFalse(self.numbers.search([('sid', '=', SID)]))
        self.assertFalse(self.callers.search([('sid', '=', CALLER)]))
        self.assertFalse(self.api.changes)

    def test_stale_review_and_ownership_changes_block_apply(self):
        self.settings.action_twilio_review_catalog()
        self.api.next['friendly_name'] = 'Changed'
        with self.assertRaises(UserError):
            self._apply_catalog()
        self.settings.action_twilio_review_catalog()
        self.numbers.create({'phone_number': NUMBER, 'friendly_name': 'Created in another tab'})
        with self.assertRaises(UserError):
            self._apply_catalog()
        self.settings.action_twilio_review_catalog()
        other_admin = new_test_user(self.env, login='othercatalogadmin', groups='base.group_user,connect.group_admin')
        with self.assertRaises(UserError):
            self.settings.with_user(other_admin).with_context(
                twilio_review_revision=self.settings.twilio_catalog_revision).action_twilio_import_catalog()
        with self.assertRaises(AccessError):
            self.settings.write({'twilio_catalog_revision': 'forged'})
        self.settings.account_sid = OTHER
        self.assertFalse(self.settings.twilio_catalog_revision)
        with self.assertRaises(UserError):
            self._apply_catalog()
        self.assertFalse(self.api.changes)

    def test_malformed_replayed_or_wrong_account_page(self):
        self.settings.twilio_catalog_scope = 'numbers'
        self.api.next['account_sid'] = OTHER
        with self.assertRaises(UserError):
            self.settings.action_twilio_review_catalog()
        self.api.next.update(account_sid=ACCOUNT, sid=SID)
        with self.assertRaises(UserError):
            self.settings.action_twilio_review_catalog()
        self.api.calls.clear()
        for bad in ['/2010-04-01/Accounts/' + OTHER + '/IncomingPhoneNumbers.json?Page=2',
                    PREFIX + '/IncomingPhoneNumbers.json?PageToken=x&PageToken=y',
                    PREFIX + '/IncomingPhoneNumbers.json?unexpected=1']:
            self.api.second_page = bad
            with self.assertRaises(UserError):
                self.settings.action_twilio_review_catalog()
        self.assertEqual(len(self.api.calls), 3)
        self.assertFalse(self.api.changes)

    def test_reject_unsafe_origin_and_offsite_transport(self):
        for url in ('http://public.example.org/', 'https://admin:x@example.org/', 'https://localhost/',
                    'https://127.0.0.1/', 'https://example.org/a/../b', 'https://example.org/?password=x'):
            with self.assertRaises(ValidationError):
                validate_origin(url)
        validate_origin('https://pbx.example.org/odoo')
        self.settings.twilio_catalog_scope = 'senders'
        data = response({'senders': [self.api.sender],
                         'meta': {'key': 'senders', 'next_page_url': 'https://unexpected.example.org/v2/Channels/Senders?Page=1'}})
        with patch.object(TwilioTransport, 'request', return_value=data) as http:
            with self.assertRaises(UserError):
                self.settings.action_twilio_review_catalog()
            http.assert_called_once()

    def test_constrained_catalog_goes_through_admin_and_keeps_drafts(self):
        for model in (self.numbers, self.callers, self.senders, self.templates, self.domains):
            with self.assertRaises(AccessError):
                model.with_user(self.operator).sync()
        for operation in ('action_twilio_review_catalog', 'action_twilio_import_catalog',
                          'action_twilio_compare_route', 'action_twilio_publish_route'):
            with self.assertRaises(AccessError):
                getattr(self.settings.with_user(self.operator), operation)()
        self.assertFalse(self.api.calls)
        action = self.senders.action_sync()
        self.assertEqual(action['view_id'], self.env.ref('connect_twilio.connect_settings_form_twilio_import').id)
        self.assertEqual(self.settings.twilio_catalog_scope, 'senders')
        self.assertFalse(self.senders.search([('sid', '=', SENDER)]))
        self.assertFalse(self.api.changes)

    def _select_number(self, **values):
        number = self.numbers.create(dict({'phone_number': NUMBER, 'sid': SID}, **values))
        self.settings.write({'twilio_route_kind': 'voice', 'twilio_route_number': number.id})
        return number

    def test_secret_handling_and_rotation(self):
        admin = new_test_user(self.env, login='keyadmin', groups='base.group_user,connect.group_admin')
        settings = self.settings.with_user(admin)
        settings.write({'twilio_webhook_key': 'webhooks_sharedkey_first', 'display_twilio_webhook_secret': 'test_only'})
        self.assertEqual(settings.display_twilio_webhook_secret, '****')
        self.assertEqual(self.settings.sudo().twilio_webhook_secret, 'test_only')
        self.assertFalse(settings.get_param('twilio_webhook_secret'))
        for field in ('twilio_webhook_key', 'twilio_webhook_secret', 'display_twilio_webhook_secret'):
            self.assertFalse(settings.with_user(self.operator).get_param(field))
        settings.write({'display_twilio_webhook_secret': '****'})
        self.assertEqual(self.settings.sudo().twilio_webhook_secret, 'test_only')
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            settings.twilio_webhook_next_key = 'webhooks_sharedkey_first'
        settings.twilio_webhook_key = 'webhooks_sharedkey_other'
        self.assertFalse(self.settings.sudo().twilio_webhook_secret)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            settings.twilio_signature_mode = 'shared'
        settings.with_context(skip_protected_fields=True).write({'display_twilio_webhook_secret': 'private'})
        self.assertEqual(settings.display_twilio_webhook_secret, '****')
        settings.twilio_signature_mode = 'shared'
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            settings.twilio_verify_requests = False

    def test_expired_reviews_make_no_api_calls(self):
        self._select_number()
        self.settings.twilio_allow_routing = True
        self.settings.action_twilio_review_catalog()
        self.settings.action_twilio_compare_route()
        count = len(self.api.calls)
        later = fields.Datetime.now() + timedelta(minutes=16)
        with patch.object(fields.Datetime, 'now', return_value=later):
            for apply in (self._apply_catalog, self._apply_route):
                with self.assertRaises(UserError):
                    apply()
        self.assertEqual(len(self.api.calls), count)
        self.assertFalse(self.api.changes)

    def test_route_change_requires_a_fresh_verified_comparison(self):
        record = self._select_number()
        record.write({'friendly_name': 'For the team', 'destination': 'user'})
        self.assertFalse(self.api.calls)
        self.settings.action_twilio_compare_route()
        report = self.settings.twilio_route_preview
        self.assertIn('other.example.org', report)
        self.assertNotIn('secret', report)
        self.assertNotIn('hidden', report)
        self.assertNotIn('token', report)
        with self.assertRaises(UserError):
            self._apply_route()
        self.settings.twilio_allow_routing = True
        self.settings.twilio_verify_requests = False
        with self.assertRaises(ValidationError):
            self._apply_route()
        self.settings.twilio_verify_requests = True
        self.api.number['voice_url'] = 'https://other.example.org/new'
        with self.assertRaises(UserError):
            self._apply_route()
        self.assertFalse(self.api.changes)
        self.settings.action_twilio_compare_route()
        self._apply_route()
        self.assertFalse(self.settings.twilio_route_revision)
        self.assertEqual(len(self.api.changes), 1)
        method, path, body = self.api.changes[0]
        self.assertEqual((method, path), ('POST', PREFIX + '/IncomingPhoneNumbers/' + SID + '.json'))
        self.assertEqual(body, {
            'VoiceUrl': 'https://site.example.org/twilio/webhook/number#e=ashburn', 'VoiceMethod': 'POST',
            'StatusCallback': 'https://site.example.org/twilio/webhook/callstatus#e=ashburn',
            'StatusCallbackMethod': 'POST'})
        with self.assertRaises(UserError):
            self._apply_route()
        self.settings.twilio_route_kind = 'sms'
        self.settings.action_twilio_compare_route()
        self._apply_route()
        self.assertEqual(self.api.changes[1][2], {
            'SmsUrl': 'https://site.example.org/twilio/webhook/message#e=ashburn', 'SmsMethod': 'POST'})

    def test_number_sms_fallback_does_not_change_voice(self):
        number = self._select_number()
        self.settings.write({'twilio_route_kind': 'sms', 'twilio_allow_routing': True, 'api_fallback_url': False,
                             'twilio_message_fallback_url': False})
        self.api.number['sms_fallback_url'] = 'https://third.example.org/hidden'
        with self.assertRaisesRegex(ValidationError, 'third.example.org') as caught:
            self.settings.action_twilio_compare_route()
        self.assertNotIn('hidden', str(caught.exception))
        self.settings.twilio_message_fallback_url = 'https://backup.example.org/odoo'
        self.settings.action_twilio_compare_route()
        self._apply_route()
        self.assertEqual(self.api.changes[-1][2]['SmsFallbackUrl'],
                         'https://backup.example.org/odoo/twilio/webhook/message#e=ashburn')
        self.assertEqual(self.api.changes[-1][2]['SmsFallbackMethod'], 'POST')
        self.assertEqual(number.message_fallback_url, self.api.changes[-1][2]['SmsFallbackUrl'])
        self.assertFalse(number.voice_fallback_url)

    def test_number_with_an_existing_route_or_owner(self):
        number = self._select_number(is_ignored=True)
        with self.assertRaises(ValidationError):
            self.settings.action_twilio_compare_route()
        number.write({'is_ignored': False, 'twilio_account_sid': OTHER})
        with self.assertRaises(ValidationError):
            self.settings.action_twilio_compare_route()
        self.assertFalse(self.api.calls)
        number.twilio_account_sid = ACCOUNT
        for key, value in (('trunk_sid', 'TK' + '1' * 32), ('voice_application_sid', APP),
                           ('capabilities', {}), ('account_sid', OTHER), ('phone_number', '+12025550180'),
                           ('sid', CALLER), ('sms_application_sid', APP)):
            self.settings.twilio_route_kind = 'sms' if key.startswith('sms') else 'voice'
            with patch.dict(self.api.number, {key: value}), self.assertRaises(ValidationError):
                self.settings.action_twilio_compare_route()
        self.assertFalse(self.api.changes)

    def test_region_is_independent_of_callbacks(self):
        self._select_number()
        self.settings.write({'twilio_route_kind': 'number_region', 'twilio_allow_routing': True})
        self.api.region = None
        self.settings.action_twilio_compare_route()
        self.assertFalse(self.settings.twilio_route_revision)
        self.api.region = 'au1'
        self.settings.action_twilio_compare_route()
        self._apply_route()
        self.assertEqual(self.api.changes, [('POST', '/v2/PhoneNumbers/' + NUMBER, {'VoiceRegion': 'us1'})])

    def test_sender_routes_use_the_selected_block_only(self):
        sender = self.senders.create({'number': NUMBER, 'sid': SENDER, 'status': 'ONLINE'})
        self.settings.write({'twilio_route_kind': 'sender', 'twilio_route_sender': sender.id,
                             'twilio_allow_routing': True})
        self.settings.action_twilio_compare_route()
        self.assertNotIn('hidden', self.settings.twilio_route_preview)
        self._apply_route()
        self.assertEqual(self.api.changes[0][2], {'webhook': {
            'callback_url': 'https://site.example.org/twilio/webhook/message#e=ashburn',
            'callback_method': 'POST', 'status_callback_method': 'POST',
            'status_callback_url': 'https://site.example.org/twilio/webhook/message_status#e=ashburn'}})
        self.settings.twilio_route_kind = 'application'
        self.settings.twilio_app_sid = APP
        app = self.env['connect.twilio.twiml'].browse(self.settings.action_twilio_link_app()['res_id'])
        sender.voice_application = app
        self.api.sender['configuration']['voice_application_sid'] = None
        self.settings.action_twilio_compare_route()
        self._apply_route()
        self.assertEqual(self.api.changes[1][2], {'configuration': {'voice_application_sid': APP}})
        self.assertNotIn('secret', str(self.api.changes))
        self.settings.write({'auth_token': False, 'twilio_api_key': 'SK' + 'a' * 32,
                             'twilio_api_secret': 'test_only'})
        with self.assertRaises(ValidationError):
            self.settings.action_twilio_compare_route()
        self.settings.twilio_catalog_scope = 'senders'
        with self.assertRaises(UserError):
            self.settings.action_twilio_review_catalog()

    def _domain(self):
        return self.domains.create({'subdomain': SUBDOMAIN, 'friendly_name': 'Test domain'})

    def test_link_does_not_change_passwords_or_call_routes(self):
        domain = self._domain()
        domain.twilio_link_sid = DOMAIN
        employee = self._create_connect_user('connectcatalog', username='connectcatalog', domain=domain.id,
                                             sip_enabled=True)
        self.assertFalse(self.api.calls)
        self.api.invite_list = 'CL' + 'f' * 32
        with self.assertRaises(ValidationError):
            domain.action_twilio_link_domain()
        self.assertFalse(domain.sid)
        self.api.invite_list = LIST
        domain.action_twilio_link_domain()
        self.assertEqual((domain.sid, domain.cred_list_sid), (DOMAIN, LIST))
        self.assertEqual(employee.sid, 'CR' + '6' * 32)
        with self.assertRaises(ValidationError):
            domain.subdomain = 'renamed'
        self.assertFalse(self.api.changes)
        self.settings.write({'twilio_route_kind': 'domain', 'twilio_route_domain': domain.id,
                             'api_fallback_url': 'https://alternate.example.org/', 'twilio_allow_routing': True})
        self.settings.action_twilio_compare_route()
        self._apply_route()
        self.assertEqual(set(self.api.changes[0][2]), {
            'VoiceUrl', 'VoiceMethod', 'VoiceStatusCallbackUrl', 'VoiceStatusCallbackMethod',
            'VoiceFallbackMethod', 'VoiceFallbackUrl'})
        self.assertIn('alternate.example.org', self.api.changes[0][2]['VoiceFallbackUrl'])
        self.settings.twilio_route_kind = 'domain_region'
        self.settings.action_twilio_compare_route()
        self._apply_route()
        self.assertEqual(self.api.changes[1][2], {'VoiceRegion': 'us1'})

    def test_upgraded_domain_is_bound_to_its_account(self):
        domain = self._domain()
        domain._bind_domain(SimpleNamespace(account_sid=ACCOUNT, sid=DOMAIN, domain_name=domain.domain_name),
                            ACCOUNT, LIST)
        self.env['base'].flush()
        self.env.cr.execute('UPDATE connect_twilio_domain SET twilio_account_sid = NULL WHERE id = %s', [domain.id])
        self.env.cache.invalidate()
        with patch.dict(self.api.sip, account_sid=OTHER), self.assertRaises(ValidationError):
            domain.action_twilio_link_domain()
        self.assertFalse(domain.twilio_account_sid)
        domain.action_twilio_link_domain()
        self.assertEqual((domain.sid, domain.twilio_account_sid, domain.cred_list_sid), (DOMAIN, ACCOUNT, LIST))
        self.assertFalse(self.api.changes)
        with self.assertRaises(ValidationError):
            domain.action_twilio_link_domain()

    def test_explicit_domain_creation_never_switches_region(self):
        domain = self._domain()
        with self.assertRaises(ValidationError):
            domain.action_twilio_create_domain()
        self.assertFalse(self.api.calls)
        self.settings.write({'twilio_allow_routing': True, 'api_fallback_url': 'https://alternate.example.org/'})
        domain.action_twilio_create_domain()
        body = next(data for _, path, data in self.api.changes if path.endswith('/Domains.json'))
        self.assertIn('alternate.example.org', body['VoiceFallbackUrl'])
        self.assertEqual(body['VoiceFallbackMethod'], 'POST')
        self.assertEqual(domain.sid, DOMAIN)
        self.assertTrue(domain.twilio_provisioned)
        self.assertEqual(len(self.api.changes), 4)
        self.assertTrue(all(path.startswith(PREFIX + '/SIP/') for _, path, _ in self.api.changes))
        with self.assertRaises(ValidationError):
            domain.action_twilio_create_domain()
        self.assertEqual(len(self.api.changes), 4)

    def test_protected_domain_retirement(self):
        domain = self._domain()
        self.settings.twilio_allow_routing = True
        domain.action_twilio_create_domain()
        self.api.calls.clear()
        with self.assertRaises(ValidationError):
            domain.action_twilio_retire_domain()
        with self.assertRaises(AccessError):
            domain.twilio_provisioned = False
        domain.delete_protection = False
        with self.assertRaises(ValidationError):
            domain.action_twilio_retire_domain()
        self.api.employees = []
        domain.twilio_remove_empty_list = True
        self.api.other_domains = [dict(self.api.sip, sid='SD' + '7' * 32)]
        with self.assertRaises(ValidationError):
            domain.action_twilio_retire_domain()
        self.assertFalse(self.api.changes)
        self.api.other_domains = []
        domain.action_twilio_retire_domain()
        self.assertFalse(domain.sid)
        self.assertTrue(domain.delete_protection)
        self.assertEqual([method for method, _, _ in self.api.changes], ['DELETE'] * 4)
        self.assertEqual(self.api.changes[-1][1], PREFIX + '/SIP/CredentialLists/' + LIST + '.json')

    def test_linked_domain_and_credential_removal_are_local(self):
        domain = self._domain()
        domain.twilio_link_sid = DOMAIN
        domain.action_twilio_link_domain()
        employee = self._create_connect_user('connectcatalog', username='connectcatalog', domain=domain.id,
                                             sip_enabled=True)
        employee.action_twilio_link_credential()
        self.assertTrue(employee.sid)
        self.assertFalse(employee.twilio_sip_managed)
        with self.assertRaises(ValidationError):
            employee.delete_sip_account()
        employee.unlink()
        self.settings.twilio_allow_routing = True
        domain.delete_protection = False
        with self.assertRaises(ValidationError):
            domain.action_twilio_retire_domain()
        domain.unlink()
        self.assertFalse(self.api.changes)

    def test_provisioned_sip_user_and_password_change(self):
        domain = self._domain()
        self.settings.twilio_allow_routing = True
        domain.action_twilio_create_domain()
        employee = self._create_connect_user('connectcatalog', username='connectcatalog', domain=domain.id,
                                             sip_enabled=True)
        self.api.calls.clear()
        password = employee.generate_twilio_password()
        employee.password = password
        self.assertEqual(employee.password, '****')
        self.assertTrue(employee.twilio_sip_managed)
        self.assertEqual(self.api.changes[0][2], {'Username': employee.username, 'Password': password})
        with self.assertRaises(AccessError):
            employee.with_user(self.operator).delete_sip_account()
        self.api.employees[0]['username'] = 'another'
        with self.assertRaises(ValidationError):
            employee.password = employee.generate_twilio_password()
        with self.assertRaises(ValidationError):
            employee.delete_sip_account()
        self.api.employees[0]['username'] = employee.username
        employee.password = employee.generate_twilio_password()
        self.assertEqual(set(self.api.changes[1][2]), {'Password'})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            employee.unlink()
        employee.delete_sip_account()
        self.assertFalse(employee.sid)
        self.assertFalse(employee.twilio_sip_managed)
        self.assertEqual([entry[0] for entry in self.api.changes], ['POST', 'POST', 'DELETE'])

    def test_credential_missing_in_twilio_can_be_unbound(self):
        domain = self._domain()
        self.settings.twilio_allow_routing = True
        domain.action_twilio_create_domain()
        employee = self._create_connect_user('connectcatalog', username='connectcatalog', domain=domain.id,
                                             sip_enabled=True)
        employee.password = employee.generate_twilio_password()
        self.api.employees = []
        self.api.calls.clear()
        employee.delete_sip_account()
        self.assertFalse(employee.sid or employee.twilio_sip_managed or employee.password)
        self.assertFalse(self.api.changes)
        employee.unlink()

    def test_employee_moves_to_a_domain_after_an_account_switch(self):
        domain = self._domain()
        self.settings.twilio_allow_routing = True
        domain.action_twilio_create_domain()
        employee = self._create_connect_user('connectcatalog', username='connectcatalog', domain=domain.id,
                                             sip_enabled=True)
        employee.password = employee.generate_twilio_password()
        other = self.domains.create({'subdomain': SUBDOMAIN + 'new', 'friendly_name': 'New account'})
        with self.assertRaises(ValidationError):
            employee.domain = other
        self.assertTrue(employee.sid)
        self.settings.account_sid = OTHER
        self.api.calls.clear()
        with Form(employee) as form:
            form.domain = other
        self.assertEqual(employee.domain, other)
        self.assertFalse(employee.sid or employee.twilio_sip_managed or employee.password)
        self.assertFalse(self.api.calls)
        employee.unlink()

    def test_caller_id_changes_are_account_scoped(self):
        caller = self.callers.create({'friendly_name': 'External', 'number': self.api.caller['phone_number']})
        self.assertTrue(self.callers.sudo().update_status({'AccountSid': ACCOUNT, 'Called': caller.number,
                                                            'VerificationStatus': 'failed'}))
        self.assertEqual(caller.status, 'validation failed')
        caller.validate()
        self.assertEqual(caller.validation_code, '987654')
        self.assertEqual(caller.status, 'not validated')
        callback = {'AccountSid': ACCOUNT, 'VerificationStatus': 'success', 'Called': caller.number,
                    'OutgoingCallerIdSid': CALLER}
        self.assertFalse(self.callers.sudo().update_status(dict(callback, AccountSid=OTHER)))
        self.assertTrue(self.callers.sudo().update_status(callback))
        self.assertFalse(caller.validation_code)
        self.assertEqual(caller.status, 'validated')
        for vals in ({'number': '+12025550177'}, {'callerid_type': 'number'}):
            with self.subTest(vals=vals), self.assertRaises(ValidationError):
                caller.write(vals)
        self.api.calls.clear()
        caller.friendly_name = 'Branch'
        self.assertEqual(self.api.changes[0][2], {'FriendlyName': 'Branch'})
        self.settings.twilio_allow_routing = True
        caller.is_default = True
        with self.assertRaises(ValidationError):
            caller.action_twilio_remove_caller()
        caller.is_default = False
        self.settings.account_sid = OTHER
        self.assertFalse(self.callers._active(caller))
        with self.assertRaises(ValidationError):
            caller.action_twilio_remove_caller()
        self.settings.account_sid = ACCOUNT
        caller.action_twilio_remove_caller()
        self.assertEqual(self.api.changes[1][0], 'DELETE')
        self.assertFalse(caller.sid)
        self.callers.sudo().update_status(callback)
        caller.unlink()
        self.assertEqual(len(self.api.changes), 2)

    def test_template_lifecycle_never_uses_stored_approval_urls(self):
        template = self.templates.create({
            'friendly_name': 'Order Alert', 'language': self.env.ref('base.lang_en').id,
            'content_type': 'twilio/text', 'body': 'Item ready', 'category': 'UTILITY'})
        with self.assertRaises(ValidationError):
            template.action_fetch_approval_status()
        with self.assertRaises(AccessError):
            template.with_user(self.operator).create_in_twilio()
        self.assertFalse(self.api.calls)
        template.create_in_twilio()
        self.assertEqual(template.sid, CONTENT)
        self.assertEqual(self.api.changes[0][2]['types'], {'twilio/text': {'body': 'Item ready'}})
        template.write({'approval_fetch': 'https://untrusted.example.org/', 'approval_create_link': 'http://bad/'})
        template.action_approve()
        self.assertEqual(template.status, 'received')
        self.assertEqual(self.api.changes[1][2], {'name': 'order_alert', 'category': 'UTILITY'})
        reply = SimpleNamespace(account_sid=ACCOUNT, sid=CONTENT, status='received', category='ALERT',
                                rejection_reason=None, allow_category_change=None)
        with patch('odoo.addons.connect_twilio.models.message_content_template.request', return_value=reply):
            template._twilio_submit_for_approval()
        self.assertEqual(template.category, 'UTILITY')
        template.action_fetch_approval_status()
        self.assertEqual(template.status, 'approved')
        self.assertTrue(all(path.startswith('/v1/Content') for _, path, _, _ in self.api.calls))
        with self.assertRaises(ValidationError):
            template.delete_in_twilio()
        self.settings.twilio_allow_message_removal = True
        with patch.dict(self.api.content, {'account_sid': OTHER}), self.assertRaises(ValidationError):
            template.delete_in_twilio()
        self.assertEqual(len(self.api.changes), 2)
        template.delete_in_twilio()
        self.assertEqual((template.sid, template.status), (False, 'unsubmitted'))
        self.assertEqual(template.body, 'Item ready')
        self.assertEqual(self.api.changes[2][:2], ('DELETE', '/v1/Content/' + CONTENT))
        template.create_in_twilio()
        template.unlink()
        self.assertEqual(len(self.api.changes), 4)


@tagged('at_install', '-post_install')
class TestTwilioTransport(TwilioTestCommon):
    def test_transport_stays_on_https_and_does_not_follow_redirects(self):
        client = TwilioTransport(timeout=15)
        with patch('twilio.http.http_client.TwilioHttpClient.request') as send:
            for url in ('http://api.twilio.com/', 'https://twilio.com.example.org/',
                        'https://foo@api.twilio.com/', 'https://localhost/', 'https://api.twilio.com/x#bad'):
                with self.assertRaises(ValidationError):
                    client.request('GET', url)
            with self.assertRaises(ValidationError):
                client.request('POST', 'https://pricing.twilio.com/v2/Voice/Countries')
            with self.assertRaises(ValidationError):
                client.request('GET', 'https://pricing.dublin.ie1.twilio.com/v2/Voice/Countries')
            for host in ('lookups', 'numbers'):
                with self.assertRaises(ValidationError):
                    client.request('POST', 'https://%s.twilio.com/v2/PhoneNumbers' % host)
                with self.assertRaises(ValidationError):
                    client.request('GET', 'https://%s.evil.twilio.com/' % host)
            for url in ('https://events.twilio.com/v2/Sinks', 'https://events.example.org/v1/Sinks',
                        'https://events.x.twilio.com/v1/Sinks', 'https://events.twilio.com/'):
                with self.assertRaises(ValidationError):
                    client.request('POST', url)
            bulk = 'https://bulkexports.twilio.com/v1/Exports/'
            for method, suffix in [('GET', 'Video/Days'), ('GET', 'Calls/Days/something'),
                                   ('DELETE', 'Calls'), ('POST', 'Calls/Days'), ('POST', 'Jobs/JS' + 'a' * 32),
                                   ('POST', 'Messages/Configuration?x=1'), ('DELETE', 'Messages/Jobs')]:
                with self.assertRaises(ValidationError):
                    client.request(method, bulk + suffix)
            port = 'https://numbers.twilio.com/v1/Porting/PortIn'
            parent = port + '/KW' + '1' * 32
            child = parent + '/PhoneNumber/PU' + '2' * 32
            for method, url in [('POST', parent), ('POST', port + '?bad=1'), ('DELETE', port),
                                ('DELETE', parent + '/Other'), ('DELETE', child + '?bad=1'),
                                ('POST', port.replace('numbers', 'lookups'))]:
                with self.assertRaises(ValidationError):
                    client.request(method, url)
            send.assert_not_called()
            for method, suffix in [('GET', 'Calls'), ('GET', 'Messages/Days/2026-01-03'),
                                   ('GET', 'Participants/Days'), ('GET', 'Jobs/JS' + 'a' * 32),
                                   ('POST', 'Conferences/Configuration'), ('POST', 'Messages/Jobs'),
                                   ('DELETE', 'Jobs/JS' + 'a' * 32)]:
                client.request(method, bulk + suffix, allow_redirects=True)
                self.assertIs(send.call_args.kwargs['allow_redirects'], False)
            for method, url in [('POST', port), ('DELETE', parent), ('DELETE', child)]:
                client.request(method, url, allow_redirects=True)
                self.assertIs(send.call_args.kwargs['allow_redirects'], False)
            for url in ('https://lookups.twilio.com/v2/PhoneNumbers/', 'https://numbers.twilio.com/v2/RegulatoryCompliance/',
                        'https://api.dublin.ie1.twilio.com/', 'https://content.twilio.com/v1/Content',
                        'https://events.twilio.com/v1/Sinks', 'https://pricing.twilio.com/v2/Voice/Countries'):
                client.request('GET', url, allow_redirects=True)
                self.assertIs(send.call_args.kwargs['allow_redirects'], False)
