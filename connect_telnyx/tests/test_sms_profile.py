from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from ..models.queue_agent import SIGNED_DOMAIN
from ..models.settings import Settings
from .common import TelnyxTestCommon, receive_subscription


@tagged('post_install', '-at_install')
class TestTelnyxSmsProfile(TelnyxTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('telnyx_messaging_profile_id', 'ordinary-check')
        cls.Profiles = cls.env['connect.telnyx.sms.profile']
        cls.user = cls._create_connect_user('sms_pool_user', message_provider='telnyx').user
        cls._grant_group(cls.user, 'connect.group_user')
        cls.number = cls.env['connect.telnyx.number'].with_context(no_telnyx_create=True).create({
            'phone_number': '+12025550144', 'sid': 'pool-number', 'routing_company_id': cls.env.company.id})
        cls.Messages = cls.env['connect.message'].with_user(cls.user)
        cls.webhook = cls.env['connect.message'].with_user(cls.env.ref('connect.user_connect_webhook')).with_context(
            telnyx_signed_domain=SIGNED_DOMAIN)

    def setUp(self):
        super().setUp()
        self.pool = {'long_code_weight': 4, 'toll_free_weight': 2, 'geomatch': True,
                     'skip_unhealthy': False, 'sticky_sender': False}
        self.item = {'id': 'ordinary-check', 'enabled': True, 'name': 'Customer messaging',
                     'v1_secret': 'do-not-store', 'number_pool_settings': self.pool,
                     'redaction_enabled': False, 'redaction_level': 2}
        self.line = {'id': self.number.sid, 'phone_number': self.number.phone_number,
                     'messaging_profile_id': self.item['id'], 'features': {
                         'sms': {'domestic_two_way': True}, 'mms': {'domestic_two_way': True}}}
        self.inbox = {'id': 'inbound-profile', 'type': 'SMS', 'text': 'Private message',
                      'from': {'phone_number': '+12025550137'}, 'to': [{'phone_number': self.number.phone_number}],
                      'messaging_profile_id': self.item['id']}
        self.receipt = {'id': 'pooled-msg', 'from': {'phone_number': self.number.phone_number}}
        self.writes = []
        self.ignore = False
        for model, method, kwargs in [
                (Settings, '_telnyx_api_request', {'side_effect': self.provider}),
                (type(self.settings), '_telnyx_check_binding', {'return_value': True}),
                (type(self.env['oduist.license']), 'check_license', {'return_value': True})]:
            obj = patch.object(model, method, **kwargs)
            obj.start()
            self.addCleanup(obj.stop)

    def provider(self, method, path, **kwargs):
        if method == 'GET' and path == 'phone_numbers/messaging':
            return {'data': [deepcopy(self.line)], 'meta': {'total_pages': 1}}
        if method == 'GET' and path == 'messaging_profiles/ordinary-check':
            return {'data': deepcopy(self.item)}
        self.writes.append((method, path, kwargs['payload']))
        if method == 'PATCH' and path == 'messaging_profiles/ordinary-check':
            if not self.ignore:
                self.item.update(kwargs['payload'])
            return {'data': deepcopy(self.item)}
        if method == 'POST' and path == 'messages/number_pool':
            return {'data': deepcopy(self.receipt)}
        raise AssertionError((method, path))

    def open(self):
        return self.Profiles.browse(self.Profiles.action_open_current()['res_id'])

    def ready(self):
        self.pool['sticky_sender'] = True
        row = self.open()
        row.offer_pool = True
        return row

    def test_accounts_without_pool_or_redaction_and_no_credential_snapshot(self):
        self.item.update(number_pool_settings=None)
        self.item.pop('redaction_enabled')
        self.line.update(messaging_profile_id=None, features={'sms': None, 'mms': None},
                         eligible_messaging_products=[None])
        row = self.open()
        self.assertNotIn('do-not-store', str(row.read(['snapshot'])))
        self.assertEqual((row.count_total, row.count_eligible, row.count_attached), (1, 0, 0))
        self.assertFalse(row.redaction_available)
        with self.assertRaises(UserError):
            row.want_redaction = '1'
        row.want_sticky = True
        with self.assertRaises(UserError):
            row.action_apply()
        self.assertFalse(self.writes)
        with self.assertRaises(AccessError):
            self.Profiles.with_user(self.user).action_open_current()
        with self.assertRaises(AccessError):
            row.with_user(self.user).read(['profile_sid'])
        with self.assertRaises(AccessError):
            row.write({'sticky': True})

    def test_preserve_weights_compare_preflight_and_detect_silently_ignored_patch(self):
        row = self.open()
        row.want_sticky = True
        self.pool['geomatch'] = False
        with self.assertRaises(UserError):
            row.action_apply()
        self.assertFalse(self.writes)
        row.action_refresh()
        row.want_sticky = True
        row.action_apply()
        self.assertTrue(row.sticky)
        self.assertEqual(self.writes[0][2], {'number_pool_settings': dict(self.pool, sticky_sender=True)})
        self.ignore = True
        row.want_redaction = '2'
        row.action_apply()
        self.assertTrue(row.uncertain)
        self.assertTrue(row._private())
        self.assertFalse(row.offer_pool)
        with self.assertRaises(UserError):
            row.action_apply()
        self.assertEqual(len(self.writes), 2)
        row.action_refresh()
        self.assertFalse(row._private())

    def test_sender_pool_matches_profile_and_verified_receipt_only(self):
        row = self.ready()
        self.receipt.pop('from')
        self.Messages.send('+12025550137', 'Test', telnyx_pool=True)
        self.assertEqual(self.writes, [('POST', 'messages/number_pool', {
            'to': '+12025550137', 'type': 'SMS', 'text': 'Test', 'messaging_profile_id': row.profile_sid})])
        receipt = self.Messages.search([('message_sid', '=', 'pooled-msg')])
        self.assertTrue(receipt.telnyx_pooled)
        self.assertEqual(receipt.from_number, 'Awaiting Telnyx sender')
        payload = {'id': 'pooled-msg', 'messaging_profile_id': 'other',
                   'from': {'phone_number': self.number.phone_number}, 'to': [{'status': 'delivered'}]}
        event = {'data': {'event_type': 'message.finalized', 'payload': payload}}
        self.webhook._telnyx_receive(event)
        self.assertNotEqual(receipt.status, 'delivered')
        payload['messaging_profile_id'] = row.profile_sid
        self.webhook._telnyx_receive(event)
        self.assertEqual(receipt.status, 'delivered')
        self.assertEqual(receipt.from_number, self.number.phone_number)
        with self.assertRaises(AccessError):
            receipt.write({'from_number': '+12025550139'})

    def test_no_pool_substitution_on_opt_out_or_number_drift(self):
        row = self.ready()
        receive_subscription(self.env, profile=row.profile_sid, sender=self.number.phone_number)
        with self.assertRaisesRegex(ValidationError, 'opted out'):
            self.Messages.send('+12025550137', 'Test', telnyx_pool=True)
        self.number.routing_company_id = False
        with self.assertRaises(UserError):
            self.Messages.send('+12025550138', 'Test', telnyx_pool=True)
        self.assertFalse(self.writes)
        row.action_refresh()
        self.assertFalse(row.offer_pool)

    def test_masked_inbound_and_outbound_skip_partner_chatter_media_and_retry(self):
        row = self.open()
        row.mask_local = True
        partner = self.env['res.partner'].create({'name': 'Company', 'phone': '+12025550137'})
        self.inbox.update(media=[{'url': 'https://example.test/secret.jpg', 'content_type': 'image/jpeg'}])
        with patch.object(type(partner), 'get_partner_by_number') as lookup, patch.object(
                type(self.Messages), 'telnyx_client_send', return_value=SimpleNamespace(id='outbound-private')):
            self.Messages.send(partner.phone, 'Body', partner.id, 'res.partner', self.number.phone_number)
            self.webhook._telnyx_receive({'data': {'event_type': 'message.received', 'payload': self.inbox}})
            lookup.assert_not_called()
        rows = self.Messages.search([('message_sid', 'in', ['inbound-profile', 'outbound-private'])])
        self.assertEqual(len(rows), 2)
        for receipt in rows:
            self.assertTrue(receipt.telnyx_masked)
            self.assertIn('+1202555****', (receipt.from_number, receipt.to_number))
            self.assertFalse(receipt.body or receipt.partner or receipt.res_id or receipt.media_url)
            with self.assertRaises(ValidationError):
                receipt.action_retry()
        self.assertFalse(self.writes)

    def test_carrier_redacted_inbound_never_creates_a_contact_even_before_review(self):
        self.inbox['from']['phone_number'] = '+1202555****'
        with patch.object(type(self.env['res.partner']), 'get_partner_by_number') as lookup:
            self.webhook._telnyx_receive({'data': {'event_type': 'message.received', 'payload': self.inbox}})
            lookup.assert_not_called()
        self.assertTrue(self.Messages.search([('message_sid', '=', self.inbox['id'])]).telnyx_masked)
