from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged

from ..models.twilio_api import TwilioTransport
from .common import TwilioTestCommon, response
from .test_catalog import ACCOUNT, DOMAIN, LIST, OTHER, PREFIX, SUBDOMAIN, CatalogHTTP

SECOND = 'CL' + uuid4().hex
ACL = 'AL' + uuid4().hex
SIP = PREFIX + '/SIP/'
ROOT = SIP + 'Domains/' + DOMAIN + '/'
DIRECT = ('CredentialListMappings', 'IpAccessControlListMappings')


class AccessHTTP(CatalogHTTP):
    def __init__(self):
        super().__init__()
        self.secondary = dict(self.mapping, sid=SECOND, friendly_name='Contractors')
        self.acl = dict(self.mapping, sid=ACL, friendly_name='Site')
        self.users = [dict(self.employees[0], sid='CR' + uuid4().hex, credential_list_sid=SECOND,
                           username='do-not-store-me')]
        self.addresses = [{'sid': 'IP' + uuid4().hex, 'account_sid': ACCOUNT, 'ip_access_control_list_sid': ACL,
                           'ip_address': '192.0.2.35', 'cidr_prefix_length': 28}]
        self.collections = {
            'Auth/Calls/' + DIRECT[0]: [LIST], 'Auth/Calls/' + DIRECT[1]: [],
            'Auth/Registrations/' + DIRECT[0]: [LIST], DIRECT[0]: [LIST], DIRECT[1]: [],
        }
        self.resources = {LIST: self.mapping, SECOND: self.secondary, ACL: self.acl}
        self.direct_domain = DOMAIN
        self.timeout = self.lost = self.paged = self.broken = self.rejected = False

    def __call__(self, method, url, **kwargs):
        path = urlsplit(url).path
        data = kwargs.get('data') or {}
        self.calls.append((method, path, data, kwargs.get('params') or {}))
        if self.rejected and method != 'GET':
            return response({'code': 21409, 'message': 'secret'}, 400)

        def page(key, items):
            if not self.paged:
                return response({key: items})
            split = len(items) // 2
            if (kwargs.get('params') or {}).get('PageToken'):
                return response({key: items[split:], 'next_page_uri': None})
            pointer = path + '?Page=1&PageToken=more'
            if self.broken and key == 'ip_addresses':
                pointer = SIP + 'Domains.json?Page=1&PageToken=wrong'
            return response({key: items[:split], 'next_page_uri': pointer})

        for key, ids in self.collections.items():
            direct = key in DIRECT
            attrs = {'domain_sid': self.direct_domain} if direct else {}
            if path == ROOT + key + '.json':
                is_ip = key.endswith(DIRECT[1])
                if method == 'GET':
                    items = [dict(self.resources[sid], **attrs) for sid in ids]
                    name = 'ip_access_control_list_mappings' if is_ip else 'credential_list_mappings'
                    return page(name if direct else 'contents', items)
                sid = data['IpAccessControlListSid' if is_ip else 'CredentialListSid']
                if not self.lost:
                    ids.append(sid)
                if self.timeout:
                    raise TimeoutError('secret')
                return response(dict(self.resources[sid], **attrs), 201)
            if path.startswith(ROOT + key + '/'):
                sid = path.split('/')[-1][:-5]
                if sid not in ids:
                    return response({'code': 20404}, 404)
                if method == 'DELETE':
                    ids.remove(sid)
                    return response(None, 204)
                return response(dict(self.resources[sid], **attrs))
        if path == SIP + 'CredentialLists.json':
            return page('credential_lists', [self.mapping, self.secondary])
        if path == SIP + 'CredentialLists/' + SECOND + '/Credentials.json':
            return page('credentials', self.users)
        if path == SIP + 'CredentialLists/' + LIST + '.json' and method == 'POST':
            self.mapping['friendly_name'] = data['FriendlyName']
            return response(self.mapping)
        if path == SIP + 'CredentialLists/' + SECOND + '.json':
            return response(self.secondary)
        if path == SIP + 'IpAccessControlLists/' + ACL + '.json':
            return response(self.acl)
        if path == SIP + 'IpAccessControlLists/' + ACL + '/IpAddresses.json':
            return page('ip_addresses', self.addresses)
        self.calls.pop()
        return super().__call__(method, url, **kwargs)


@tagged('at_install', '-post_install')
class TestSipAccess(TwilioTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].search([], limit=1)
        cls.settings.write(dict(account_sid=ACCOUNT, auth_token=uuid4().hex, twilio_verify_requests=True,
                                twilio_signature_mode='token', twilio_region='us1'))
        cls.settings.write(dict(twilio_allow_routing=True, twilio_manage_sip_access=True))
        cls.operator = new_test_user(cls.env, login='sip-access-user', groups='base.group_user,connect.group_user')

    def setUp(self):
        super().setUp()
        self.api = AccessHTTP()
        self.startPatcher(patch.object(TwilioTransport, 'request', side_effect=self.api))
        self.domain = self.env['connect.twilio.domain'].create(
            dict(subdomain=SUBDOMAIN, friendly_name='Sample', twilio_link_sid=DOMAIN))
        self.domain.action_twilio_link_domain()
        self.api.calls.clear()

    def _review(self, op='attach', target=SECOND, direct=False, ack=True):
        self.domain.write({'twilio_sip_operation': op, 'twilio_sip_target': target, 'twilio_sip_ack': ack,
                           'twilio_sip_name': 'Office phones' if op == 'rename' else False,
                           'twilio_sip_direct': direct})
        self.domain.action_twilio_sip_review()
        return self.domain.with_context(twilio_review_revision=self.domain.twilio_sip_review_revision)

    def test_domain_reader_never_sees_access_review(self):
        for user in (self.operator, self.env.ref('connect.user_connect_webhook')):
            record = self.domain.with_user(user)
            for key in ('twilio_sip_review_preview', 'cred_list_sid', 'twilio_sip_target'):
                with self.assertRaises(AccessError):
                    record.read([key])
            with self.assertRaises(AccessError):
                record.action_twilio_sip_review()
            with self.assertRaises(AccessError):
                record.action_twilio_sip_apply()
        with self.assertRaises(AccessError):
            self.domain.write({'twilio_sip_review_revision': uuid4().hex})
        self.assertFalse(self.api.calls)

    def test_inspect_directory_and_rename_only(self):
        review = self._review('inspect', False)
        self.assertIn('Contractors', review.twilio_sip_review_preview)
        self.assertFalse(review.twilio_sip_review_revision)
        self.assertFalse(self.api.changes)
        self._review('rename', False).action_twilio_sip_apply()
        self.assertEqual(self.api.changes, [('POST', SIP + 'CredentialLists/' + LIST + '.json',
                                             {'FriendlyName': 'Office phones'})])
        self.assertIn('Verified', self.domain.twilio_sip_result)

    def test_one_invite_mapping_preserves_primary_and_register(self):
        for op in ('attach', 'detach'):
            review = self._review(op)
            self.assertNotIn('do-not-store-me', review.twilio_sip_review_preview)
            review.action_twilio_sip_apply()
            self.assertIn('Verified', self.domain.twilio_sip_result)
            self.assertFalse(self.domain.twilio_sip_ack)
            with self.assertRaises(UserError):
                review.action_twilio_sip_apply()
        self.assertEqual([x[0] for x in self.api.changes], ['POST', 'DELETE'])
        self.assertTrue(all('/Auth/Calls/' in x[1] for x in self.api.changes))
        self.assertEqual(self.api.collections['Auth/Registrations/' + DIRECT[0]], [LIST])
        self.assertEqual(self.api.collections['Auth/Calls/' + DIRECT[0]], [LIST])

    def test_empty_foreign_changed_ip_list(self):
        review = self._review(target=ACL)
        self.assertIn('192.0.2.32/28', self.domain.twilio_sip_review_preview)
        self.api.addresses[0]['cidr_prefix_length'] = 27
        with self.assertRaises(UserError):
            review.action_twilio_sip_apply()
        self.api.addresses[0]['ip_access_control_list_sid'] = 'AL' + uuid4().hex
        with self.assertRaises(ValidationError):
            self._review(target=ACL)
        self.api.addresses.clear()
        with self.assertRaises(ValidationError):
            self._review(target=ACL)
        self.assertFalse(self.api.changes)

    def test_ip_mapping_missing_post_response_no_repeat(self):
        self.api.timeout = True
        self._review(target=ACL).action_twilio_sip_apply()
        self.assertIn('Verified', self.domain.twilio_sip_result)
        with self.assertRaises(ValidationError):
            self._review(target=ACL)
        self._review('detach', ACL).action_twilio_sip_apply()
        self.api.lost = True
        self._review(target=ACL).action_twilio_sip_apply()
        self.assertIn('unconfirmed', self.domain.twilio_sip_result)
        self.assertEqual([x[0] for x in self.api.changes], ['POST', 'DELETE', 'POST'])
        self.assertTrue(all('/Auth/Calls/' in x[1] for x in self.api.changes))

    def test_rejected_mapping_keeps_the_review(self):
        self.api.rejected = True
        review = self._review(target=ACL)
        with self.assertRaisesRegex(UserError, r'rejected the change \(21409\)'):
            review.action_twilio_sip_apply()
        self.assertEqual(self.domain.twilio_sip_target, ACL)
        self.assertFalse(self.domain.twilio_sip_result)
        self.api.rejected = False
        self._review(target=ACL).action_twilio_sip_apply()
        self.assertIn('Verified', self.domain.twilio_sip_result)

    def test_compatibility_writes_only_direct_domain_endpoints(self):
        for target in (SECOND, ACL):
            for op in ('attach', 'detach'):
                self._review(op, target, True).action_twilio_sip_apply()
                self.assertIn('Verified', self.domain.twilio_sip_result)
                self.assertFalse(self.domain.twilio_sip_direct)
        self.assertTrue(self.domain.twilio_sip_used_direct)
        self.assertEqual(len(self.api.changes), 4)
        self.assertFalse(any('/Auth/' in path for _, path, _ in self.api.changes))

    def test_cross_domain_and_cross_account_reviews_rejected(self):
        self.api.direct_domain = 'SD' + uuid4().hex
        with self.assertRaises(ValidationError):
            self._review(direct=True)
        self.api.secondary['account_sid'] = OTHER
        with self.assertRaises(ValidationError):
            self._review()
        self.api.sip['domain_name'] = 'other.sip.twilio.com'
        with self.assertRaises(ValidationError):
            self._review(target=ACL)
        self.assertFalse(self.api.changes)

    def test_protect_primary_and_changed_credentials(self):
        for direct in (True, False):
            with self.assertRaises(ValidationError):
                self._review('detach', LIST, direct)
        review = self._review()
        self.api.users[0]['username'] = 'different'
        with self.assertRaises(UserError):
            review.action_twilio_sip_apply()
        self.api.users[0]['username'] = self.api.employees[0]['username'].upper()
        with self.assertRaises(ValidationError):
            self._review()
        self.assertFalse(self.api.changes)

    def test_disabled_unacknowledged_and_stale_review(self):
        with self.assertRaises(AccessError):
            self._review(ack=False).action_twilio_sip_apply()
        review = self._review()
        self.domain.twilio_sip_target = ACL
        with self.assertRaises(UserError):
            review.action_twilio_sip_apply()
        review = self._review()
        self.settings.twilio_allow_routing = False
        self.assertFalse(self.settings.twilio_manage_sip_access)
        with self.assertRaises(AccessError):
            review.action_twilio_sip_apply()
        self.assertFalse(self.api.changes)

    def test_retirement_checks_remote_ip_mappings_even_without_auth_flag(self):
        self.api.collections['Auth/Calls/' + DIRECT[1]] = [ACL]
        sip = self.settings.get_client().sip
        with self.assertRaises(ValidationError):
            self.domain._check_sip_retirement(sip.domains(DOMAIN), ACCOUNT)
        self.assertFalse(self.api.changes)

    def test_follow_each_collection_without_changing_parent_resource(self):
        self.api.paged = True
        self.api.addresses.append(dict(self.api.addresses[0], sid='IP' + uuid4().hex, ip_address='192.0.2.240'))
        self.assertIn('Contractors', self._review('inspect', False, True).twilio_sip_review_preview)
        self._review('attach', SECOND, True)
        review = self._review('attach', ACL, True)
        self.assertIn('192.0.2.240/28', review.twilio_sip_review_preview)
        self.assertIn('192.0.2.32/28', review.twilio_sip_review_preview)
        self.api.broken = True
        with self.assertRaises(UserError):
            review.action_twilio_sip_apply()
        self.assertFalse(self.api.changes)
        self.assertFalse(any(path == SIP + 'Domains.json' for _, path, _, _ in self.api.calls))

    def test_ip_mapping_accepted_then_verified_on_invite_path(self):
        review = self._review('attach', ACL)
        review.action_twilio_sip_apply()
        self.assertIn('Verified', self.domain.twilio_sip_result)
        self.assertEqual(self.api.changes, [('POST', ROOT + 'Auth/Calls/IpAccessControlListMappings.json',
                                             {'IpAccessControlListSid': ACL})])
        self.assertEqual(self.api.collections['Auth/Calls/' + DIRECT[1]], [ACL])
        self.assertFalse(self.api.collections[DIRECT[1]])
        self.assertEqual(self.api.collections['Auth/Registrations/' + DIRECT[0]], [LIST])
