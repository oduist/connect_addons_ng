from odoo.addons.connect.compat import check_access
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged

from .common import TwilioTestCommon, response
from ..models.sip_access_list import ADDRESS, MODEL
from ..models.twilio_api import TwilioTransport


ACCOUNT = 'AC' + uuid4().hex
LIST = 'AL' + uuid4().hex
DOMAIN = 'SD' + uuid4().hex
TRUNK = 'TK' + uuid4().hex
IP = 'IP' + uuid4().hex
BASE = '/2010-04-01/Accounts/' + ACCOUNT + '/SIP/'
LISTS = BASE + 'IpAccessControlLists'
ROOT = LISTS + '/' + LIST


class ListsHTTP:
    def __init__(self):
        self.row = dict(account_sid=ACCOUNT, sid=LIST, friendly_name='Regional gateways')
        self.rows = {IP: dict(account_sid=ACCOUNT, sid=IP, friendly_name='Main office', ip_address='192.0.2.0',
                              ip_access_control_list_sid=LIST, cidr_prefix_length=28)}
        self.linked = self.direct = self.trunk = self.lost = False
        self.reject = None
        self.timeout = self.incomplete = self.noop = False
        self.changes = []
        self.visits = []

    def __call__(self, method, url, **kwargs):
        path = urlsplit(url).path
        self.visits.append(path)
        data = kwargs.get('data') or {}
        if method != 'GET':
            self.changes.append((method, path, data))
            if self.reject:
                return response({'code': self.reject[1], 'message': 'secret'}, self.reject[0])
        if path == LISTS + '.json':
            if method == 'POST':
                self.row = dict(account_sid=ACCOUNT, sid=LIST, friendly_name=data['FriendlyName'])
                self.rows = {}
                if self.timeout:
                    raise TimeoutError('secret')
                return response(self.row, 201)
            if (kwargs.get('params') or {}).get('PageToken'):
                return response({'ip_access_control_lists': [self.row], 'next_page_uri': None})
            return response({'ip_access_control_lists': [dict(self.row, sid='AL' + '1' * 32)],
                             'next_page_uri': path + '?Page=1&PageToken=more'})
        if path == ROOT + '.json':
            if method == 'DELETE':
                self.row = None
                return response(None, 204)
            if not self.row:
                return response({'code': 20404}, 404)
            if method == 'POST':
                self.row.update(friendly_name=data['FriendlyName'])
            elif self.lost:
                raise TimeoutError('secret')
            return response(self.row)
        if path == BASE + 'Domains.json':
            return response({'domains': [dict(account_sid=ACCOUNT, sid=DOMAIN)]})
        if path == BASE + 'Domains/' + DOMAIN + '/Auth/Calls/IpAccessControlListMappings.json':
            return response({'contents': [self.row] if self.linked else []})
        if path == BASE + 'Domains/' + DOMAIN + '/IpAccessControlListMappings.json':
            return response({'ip_access_control_list_mappings': [dict(self.row, domain_sid=DOMAIN)] if self.direct else []})
        if path == '/v1/Trunks':
            return response({'trunks': [dict(account_sid=ACCOUNT, sid=TRUNK)],
                             'meta': {'key': 'trunks', 'next_page_url': None}})
        if path == '/v1/Trunks/' + TRUNK + '/IpAccessControlLists':
            if self.incomplete:
                return response({'code': 20429, 'message': 'secret'}, 429)
            return response({'ip_access_control_lists': [dict(self.row, trunk_sid=TRUNK)] if self.trunk else [],
                             'meta': {'key': 'ip_access_control_lists', 'next_page_url': None}})
        if path.startswith(ROOT + '/IpAddresses'):
            collection = path.endswith('IpAddresses.json')
            sid = 'IP' + uuid4().hex if collection else path.split('/')[-1][:-5]
            if method == 'POST':
                item = dict(account_sid=ACCOUNT, sid=sid, friendly_name=data['FriendlyName'],
                            ip_address=data['IpAddress'], ip_access_control_list_sid=LIST,
                            cidr_prefix_length=int(data['CidrPrefixLength']))
                if not self.noop:
                    self.rows[sid] = item
                return response(item, 201 if collection else 200)
            if method == 'DELETE':
                self.rows.pop(sid)
                return response(None, 204)
            return response({'ip_addresses': list(self.rows.values())}) if collection else response(self.rows[sid])
        raise AssertionError((method, path))


@tagged('at_install', '-post_install')
class TestSipLists(TwilioTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].search([], limit=1)
        cls.settings.write(dict(account_sid=ACCOUNT, auth_token=uuid4().hex, twilio_verify_requests=True,
                                twilio_signature_mode='token', twilio_region='us1'))
        cls.settings.write(dict(twilio_allow_routing=True, twilio_manage_sip_access=True))
        cls.operator = new_test_user(cls.env, login='sip-lists-operator', groups='base.group_user,connect.group_user')

    def setUp(self):
        super().setUp()
        self.api = ListsHTTP()
        self.startPatcher(patch.object(TwilioTransport, 'request', side_effect=self.api))
        self.rec = self.env[MODEL].create({'name': 'New office'})

    def _link(self):
        self.rec.lookup = LIST
        self.rec.action_refresh()
        self.assertEqual(self.rec.sid, LIST)

    def _review(self, operation, **inputs):
        self.rec.write(dict(operation=operation, reference='Change 52', **inputs))
        self.rec.action_review()
        return self.rec.with_context(twilio_review_revision=self.rec.review_revision)

    def test_operator_and_webhook_excluded_from_both_models_and_actions(self):
        self._link()
        self.api.visits.clear()
        for user in (self.operator, self.env.ref('connect.user_connect_webhook')):
            for model in (MODEL, ADDRESS):
                for right in ('read', 'write', 'create', 'unlink'):
                    with self.assertRaises(AccessError):
                        check_access(self.env[model].with_user(user), right)
            for op in ('list', 'refresh', 'review', 'apply'):
                with self.assertRaises(AccessError):
                    getattr(self.rec.with_user(user), 'action_' + op)()
        self.assertFalse(self.api.visits)

    def test_inventory_and_import_never_change_twilio(self):
        self.rec.action_list()
        self.assertIn(LIST, self.rec.directory)
        self._link()
        self.assertFalse(self.rec.created_here)
        self.assertEqual(self.rec.address_ids.network, '192.0.2.0/28')
        self.assertEqual(self.rec.address_ids.sid, IP)
        with self.assertRaises(AccessError):
            self.rec.address_ids.network = '192.0.2.0/24'
        with self.assertRaises(AccessError):
            self.rec.address_ids.unlink()
        with self.assertRaises(AccessError):
            self.rec.created_here = True
        with self.assertRaises(ValidationError):
            self._review('retire')
        self.rec.unlink()
        self.assertFalse(self.api.changes)

    def test_create_rename_add_change_remove_and_retire(self):
        self._review('save').action_apply()
        self.assertTrue(self.rec.created_here)
        self.assertEqual(self.rec.state, 'linked')
        self._review('save', name='Remote offices').action_apply()
        self.assertEqual(self.api.row['friendly_name'], 'Remote offices')
        self._review('add', network='192.0.2.54', address_name='Site').action_apply()
        self.assertEqual(self.rec.address_ids.network, '192.0.2.54/32')
        self.assertIn('CidrPrefixLength', self.api.changes[-1][2])
        with self.assertRaises(ValidationError):
            self._review('retire')
        self._review('change', address_id=self.rec.address_ids.id, network='192.0.2.48/28',
                     address_name='Backup').action_apply()
        self.assertEqual(self.rec.address_ids.network, '192.0.2.48/28')
        self._review('remove', address_id=self.rec.address_ids.id).action_apply()
        self.assertFalse(self.rec.address_ids)
        self.api.trunk = True
        with self.assertRaises(ValidationError):
            self._review('retire')
        self.api.trunk = False
        self._review('retire').action_apply()
        self.assertEqual(self.rec.state, 'removed')
        self.assertEqual([x[0] for x in self.api.changes], ['POST'] * 4 + ['DELETE'] * 2)

    def test_reject_broad_invalid_misaligned_or_redundant_cidr(self):
        self._link()
        for address in ('0.0.0.0/0', '2001:db8::1', '192.0.2.5/24', '192.0.2.7', 'bad', '192.0.2.0/33'):
            with self.assertRaises(ValidationError):
                self._review('add', network=address, address_name='Test range')
        self.assertFalse(self.api.changes)

    def test_domain_and_trunk_impact_invalidate_review(self):
        self._link()
        self.api.linked = self.api.trunk = True
        with self.assertRaises(ValidationError):
            self._review('remove', address_id=self.rec.address_ids.id)
        review = self._review('add', network='192.0.2.32/27', address_name='Backup')
        for s in (DOMAIN, TRUNK, '32 addresses'):
            self.assertIn(s, review.review_preview)
        self.api.trunk = False
        with self.assertRaises(UserError):
            review.action_apply()
        self.api.incomplete = True
        with self.assertRaises(UserError):
            review.action_apply()
        self.assertFalse(self.api.changes)

    def test_changed_remote_member_and_unrelated_account_stop_publication(self):
        self._link()
        rec = self._review('save', name='Changed')
        self.api.rows[IP]['ip_address'] = '192.0.2.32'
        with self.assertRaises(UserError):
            rec.action_apply()
        self.api.row['account_sid'] = 'AC' + uuid4().hex
        with self.assertRaises(ValidationError):
            rec.action_refresh()
        self.assertFalse(self.api.changes)
        self.assertEqual(self.rec.address_ids.network, '192.0.2.0/28')

    def test_lost_create_needs_explicit_sid_never_retry_by_name(self):
        self.api.timeout = True
        review = self._review('save')
        review.action_apply()
        self.assertEqual(self.rec.state, 'uncertain')
        with self.assertRaises(UserError):
            review.action_apply()
        with self.assertRaises(UserError):
            self.rec.action_review()
        self._link()
        self.assertFalse(self.rec.created_here)
        self.assertEqual(len(self.api.changes), 1)

    def test_created_list_with_a_lost_readback_can_be_retired(self):
        self.api.lost = True
        self._review('save').action_apply()
        self.assertEqual((self.rec.state, self.rec.sid), ('uncertain', LIST))
        self.api.lost = False
        self.rec.action_refresh()
        self._review('retire').action_apply()
        self.assertEqual(self.rec.state, 'removed')

    def test_rejected_change_can_be_corrected(self):
        self._link()
        self.api.reject = (400, 21409)
        with self.assertRaisesRegex(UserError, r'rejected the change \(21409\)') as error:
            self._review('save', name='Refused').action_apply()
        self.assertNotIn('secret', str(error.exception))
        self.assertNotEqual(self.rec.state, 'uncertain')
        self.api.reject = (409, 20409)
        self._review('save', name='Refused').action_apply()
        self.assertEqual(self.rec.state, 'uncertain')

    def test_unnamed_address_can_be_changed(self):
        self.api.rows[IP]['friendly_name'] = None
        self._link()
        self._review('change', address_id=self.rec.address_ids.id, network='192.0.2.0/28', address_name='Main')

    def test_direct_domain_mapping_protects_the_last_address(self):
        self._link()
        self.api.direct = True
        with self.assertRaises(ValidationError):
            self._review('remove', address_id=self.rec.address_ids.id)
        self.assertIn(DOMAIN, self._review('save', name='Renamed').review_preview)

    def test_readback_and_settings_disable(self):
        self._link()
        rec = self._review('add', network='192.0.2.64/26', address_name='VPN')
        self.settings.twilio_manage_sip_access = False
        with self.assertRaises(AccessError):
            rec.action_apply()
        self.settings.twilio_manage_sip_access = True
        self.api.noop = True
        rec.action_apply()
        self.assertEqual(self.rec.state, 'uncertain')
        self.assertEqual(len(self.rec.address_ids), 1)
        self.assertEqual(len(self.api.changes), 1)

    def test_existing_entry_with_host_bits_can_be_removed(self):
        self.api.rows[IP].update(ip_address='192.0.2.5')
        self._link()
        self.assertEqual(self.rec.address_ids.network, '192.0.2.0/28')
        self._review('remove', address_id=self.rec.address_ids.id).action_apply()
        self.assertEqual(self.rec.state, 'linked')
        self.assertFalse(self.rec.address_ids)
