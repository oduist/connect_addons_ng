from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, patch

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import Form, tagged

from ..models.queue_agent import SIGNED_DOMAIN
from ..models.settings import Settings
from .common import TelnyxTestCommon, receive_subscription

API_REQUEST = Settings._telnyx_api_request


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
        self.snapshots = []
        self.read_pages = []
        self.ignore = False
        for model, method, kwargs in [
                (Settings, '_telnyx_api_request', {'side_effect': self.provider}),
                (type(self.settings), '_telnyx_check_binding', {'return_value': True})]:
            obj = patch.object(model, method, **kwargs)
            obj.start()
            self.addCleanup(obj.stop)

    def provider(self, method, path, **kwargs):
        if method == 'GET' and path == 'messaging_optouts':
            params = kwargs['params']
            self.assertEqual(params['filter[messaging_profile_id]'], self.item['id'])
            self.assertEqual(params['redaction_enabled'], 'false')
            self.read_pages.append(params['page[number]'])
            return self.snapshots.pop(0)
        if method == 'GET' and path == 'phone_numbers/messaging':
            return {'data': [deepcopy(self.line)], 'meta': {'page_number': 1, 'total_pages': 1, 'total_results': 1}}
        if method == 'GET' and path == 'messaging_profiles/ordinary-check':
            return {'data': deepcopy(self.item)}
        self.writes.append((method, path, kwargs['payload']))
        if method == 'PATCH' and path == 'messaging_profiles/ordinary-check':
            if not self.ignore:
                self.item.update(kwargs['payload'])
            return {'data': deepcopy(self.item)}
        if method == 'POST' and path == 'messages/number_pool':
            if hasattr(self, 'refusal'):
                self.settings.set_param('telnyx_api_key', 'test-key')
                with patch('odoo.addons.connect_telnyx.models.settings.requests.request', return_value=self.refusal):
                    return API_REQUEST(self.settings, method, path, **kwargs)
            return deepcopy(getattr(self, 'pool_response', {'data': self.receipt}))
        raise AssertionError((method, path))

    def open(self):
        return self.Profiles.browse(self.Profiles.action_open_current()['res_id'])

    def _block(self, **kw):
        return dict({'from': self.number.phone_number, 'to': '+12025550137',
                     'messaging_profile_id': self.item['id'], 'keyword': 'STOP',
                     'created_at': '2026-03-04 10:01:02.455000+00:00'}, **kw)

    def _list(self, rows, page=1, total=1):
        return {'data': rows, 'meta': {'total_pages': total, 'page_size': 1,
                                       'page_number': page, 'total_results': total}}

    def test_import_missed_blocks_no_opt_in_on_disappearance(self):
        row = self.open()
        first = self._list([self._block()], total=2)
        second = self._list([self._block(to='+12025550138')], page=2, total=2)
        self.snapshots = [first, second, first, second, self._list([], total=0)]
        log = self.env['connect.telnyx.sms.consent']
        row.action_import_optouts()
        self.assertIn('Added to history 2', row.optout_summary)
        self.assertNotIn('+1202', row.optout_summary)
        self.assertTrue(row.optout_checked_at)
        row.action_import_optouts()
        self.assertIn('Added to history 0', row.optout_summary)
        row.action_import_optouts()
        self.assertIn('Listed by Telnyx 0', row.optout_summary)
        self.assertEqual(self.read_pages, [1, 2, 1, 2, 1])
        self.assertFalse(self.writes)
        self.assertEqual(log.search_count([('profile_sid', '=', row.profile_sid)]), 2)
        for recipient in ('+12025550137', '+12025550138'):
            event = log._latest(recipient, row.profile_sid)
            self.assertEqual(event.source, 'snapshot')
            self.assertEqual(event.microsecond, 455000)
            with self.assertRaisesRegex(ValidationError, 'opted out'):
                log._check_send(recipient, '+12025550148', row.profile_sid)
            self.assertEqual(log._check_send(recipient, '+12025550148', 'elsewhere'), 'elsewhere')

    def test_signed_changes_outrank_older_import_and_same_stop_is_deduplicated(self):
        row = self.open()
        log = self.env['connect.telnyx.sms.consent']
        sender = self.number.phone_number
        receive_subscription(self.env, sender=sender, profile=row.profile_sid)
        self.snapshots = [self._list([self._block()]), self._list([self._block()]),
                          self._list([self._block(created_at='2026-03-04T10:01:02.455001Z')])]
        row.action_import_optouts()
        self.assertIn('Added to history 0', row.optout_summary)
        self.assertEqual(log._latest('+12025550137', row.profile_sid).source, 'message')
        receive_subscription(self.env, sender=sender, profile=row.profile_sid, keyword='START', sid='newer',
                             time='2026-03-04T10:01:02.455001Z')
        row.action_import_optouts()
        self.assertIn('Newer opt-ins 1', row.optout_summary)
        self.assertFalse(log._latest('+12025550137', row.profile_sid).blocked)
        row.action_import_optouts()
        self.assertTrue(log._latest('+12025550137', row.profile_sid).blocked)

    def test_stop_import_validates_full_profile_before_any_mutation(self):
        row = self.open()
        bad = [
            self._list([self._block(to='+12025550138')], page=1, total=2),
            self._list([self._block(to='+12025550138')], page=2, total=3),
            self._list([self._block()], page=2, total=2),
            self._list([], page=2, total=2), self._list(None, page=2, total=2), {}, None,
        ]
        for key in ('error', 'errors'):
            page = self._list([self._block(to='+12025550138')], page=2, total=2)
            bad.append(dict(page, **{key: ['unavailable']}))
            bad.append(self._list([self._block(to='+12025550138', **{key: ['unavailable']})], page=2, total=2))
        for changes in ({'messaging_profile_id': 'other'}, {'to': '+1202*****'},
                        {'to': None}, {'from': ''}, {'created_at': '2026-03-04'},
                        {'created_at': '2126-03-04T10:01:02.455001Z'}):
            bad.append(self._list([self._block(**changes)], page=2, total=2))
        for page in bad:
            self.snapshots = [self._list([self._block()], total=2), page]
            with self.assertRaises(UserError):
                row.action_import_optouts()
            self.assertFalse(row.optout_checked_at)
            self.assertFalse(self.env['connect.telnyx.sms.consent'].search_count([
                ('profile_sid', '=', row.profile_sid)]))

    def test_explicit_null_requires_verified_zero_totals(self):
        row = self.open()
        empty = dict(data=None, meta={'total_results': 0, 'total_pages': 0, 'page_size': 250, 'page_number': 1})
        self.snapshots = [empty, self._list(None), {'meta': empty['meta']}, self._list(None, total=1)]
        row.action_import_optouts()
        self.assertIn('Listed by Telnyx 0', row.optout_summary)
        for _ in range(3):
            with self.assertRaises(UserError):
                row.action_import_optouts()

    def test_employee_private_profile_and_stale_carrier_mask_cannot_import(self):
        row = self.open()
        with self.assertRaises(AccessError):
            row.with_user(self.user).action_import_optouts()
        with self.assertRaises(AccessError):
            row.write({'optout_summary': 'Forged'})
        row.mask_local = True
        with self.assertRaises(UserError):
            row.action_import_optouts()
        row.mask_local = False
        self.item['redaction_enabled'] = True
        with self.assertRaises(UserError):
            row.action_import_optouts()
        self.assertFalse(self.read_pages)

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
        for response in ({'data': self.item, 'error': 'refused'}, {'data': dict(self.item, error='refused')}):
            with patch.object(Settings, '_telnyx_api_request', return_value=response):
                with self.assertRaises(ValidationError):
                    row.action_refresh()
            self.assertTrue(row.uncertain)
            self.assertTrue(row._private())
        with patch.object(type(self.Messages), '_telnyx_client_send', return_value=SimpleNamespace(id='uncertain')):
            self.Messages.send('+12025550137', 'Private text', outgoing_callerid=self.number.phone_number)
        receipt = self.Messages.search([('message_sid', '=', 'uncertain')]).ensure_one()
        self.assertTrue(receipt.telnyx_masked)
        self.assertFalse(receipt.body)
        row.action_refresh()
        self.assertFalse(row._private())

    def test_unrelated_account_numbers_do_not_block_the_pool(self):
        row = self.ready()
        row._check_pool(mms=True)
        info = row._read_profile(self.settings, row.profile_sid)
        with patch.object(type(row), '_read_profile', return_value=dict(
                info, total=info['total'] + 1, eligible=info['eligible'] + 1, name='Renamed')):
            row._check_pool(mms=True)
        for change in ({'enabled': False}, {'attached': []}, {'redaction': '1'}, {'pool': {}}):
            with self.subTest(change=change), patch.object(
                    type(row), '_read_profile', return_value=dict(info, **change)):
                with self.assertRaises(UserError):
                    row._check_pool()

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

    def test_deferred_pool_submission_can_learn_sender_after_finalization(self):
        profile = self.ready()
        phone = '+12025550137'
        self.receipt.pop('from')
        self.receipt['to'] = [{'phone_number': phone, 'status': 'deferred'}]
        self.Messages.send(phone, 'Test', telnyx_pool=True)
        row = self.Messages.sudo().search([('message_sid', '=', 'pooled-msg')])
        self.assertEqual(row.status, 'deferred')
        payload = {'id': row.message_sid, 'messaging_profile_id': profile.profile_sid,
                   'to': [{'phone_number': phone, 'status': 'delivered'}]}
        self.webhook._telnyx_receive({'data': {'event_type': 'message.finalized', 'payload': payload}})
        self.assertEqual(row.status, 'delivered')
        payload['to'][0]['status'] = 'sent'
        payload['from'] = {'phone_number': self.number.phone_number}
        self.webhook._telnyx_receive({'data': {'event_type': 'message.sent', 'payload': payload}})
        self.assertEqual((row.status, row.from_number), ('delivered', self.number.phone_number))

    def test_early_sent_event_restores_pool_number_after_delivery(self):
        profile = self.ready()
        phone = '+12025550137'
        self.receipt.pop('from')
        payload = {'id': self.receipt['id'], 'messaging_profile_id': profile.profile_sid,
                   'from': {'phone_number': self.number.phone_number}, 'to': [{'phone_number': phone, 'status': 'sent'}]}
        self.webhook._telnyx_receive({'data': {'event_type': 'message.sent', 'payload': payload}})
        self.Messages.send(phone, 'Test', telnyx_pool=True)
        row = self.Messages.sudo().search([('message_sid', '=', 'pooled-msg')])
        payload.pop('from')
        payload['to'][0]['status'] = 'delivered'
        self.webhook._telnyx_receive({'data': {'event_type': 'message.finalized', 'payload': payload}})
        self.env['connect.telnyx.delivery']._reconcile()
        self.assertEqual((row.status, row.from_number), ('delivered', self.number.phone_number))

    def test_pool_rejects_foreign_or_conflicting_sender_and_late_receipts(self):
        profile = self.ready()
        customer = '+12025550137'
        self.receipt.pop('from')
        self.Messages.send(customer, 'Pool test', telnyx_pool=True)
        row = self.Messages.sudo().search([('message_sid', '=', 'pooled-msg')])

        def notify(status='delivered', **changes):
            payload = dict({'id': row.message_sid, 'messaging_profile_id': profile.profile_sid,
                            'from': {'phone_number': self.number.phone_number},
                            'to': [{'phone_number': customer, 'status': status}]}, **changes)
            kind = 'message.sent' if status == 'sent' else 'message.finalized'
            self.webhook._telnyx_receive({'data': {'event_type': kind, 'payload': payload}})

        foreign = {'from': {'phone_number': '+12025550150'}}
        for wrong in (foreign, {'from': []}, {'direction': 'inbound'}, {'type': 'MMS'},
                      {'record_type': 'event'}, {'messaging_profile_id': 'another'},
                      {'to': [{'phone_number': '+12025550138', 'status': 'delivered'}]},
                      {'to': [{'status': 'delivered'}, {'status': 'delivery_failed'}]}):
            notify(**wrong)
            self.assertEqual(row.status, 'sent')
            self.assertEqual(row.from_number, 'Awaiting Telnyx sender')
        notify('delivery_unconfirmed')
        self.assertEqual(row.from_number, self.number.phone_number)
        self.assertIn('Delivery unconfirmed', row.status_display)
        notify('sent')
        notify('delivered', **foreign)
        self.assertEqual(row.status, 'delivery_unconfirmed')
        notify()
        notify('sent', **foreign)
        notify('delivery_failed')
        self.assertEqual((row.status, row.from_number, row.has_error), ('delivered', self.number.phone_number, False))
        self.assertNotIn('Delivery unconfirmed', row.status_display)

    def test_pool_rejects_error_alongside_id(self):
        self.ready()
        for response in ({'data': self.receipt, 'error': 'refused'},
                         {'data': dict(self.receipt, error='refused')}):
            self.pool_response = response
            before = len(self.writes)
            with self.assertRaisesRegex(ValidationError, 'Unconfirmed'):
                self.Messages.send('+12025550137', 'Pool', telnyx_pool=True)
            self.assertEqual(len(self.writes), before + 1)
            self.assertEqual(self.writes[-1][:2], ('POST', 'messages/number_pool'))
        self.assertFalse(self.Messages.sudo().search([('message_sid', '=', 'pooled-msg')]))

    def test_pool_refusal_explains_the_carrier_code(self):
        self.ready()
        for error, text in (
                ({'code': '40300', 'title': 'Blocked due to STOP message', 'source': {'pointer': '/to'}}, 'opted out'),
                ({'code': '40010', 'title': 'Not 10DLC registered'}, '10DLC'),
                ({'code': '10015', 'title': 'Invalid value'}, 'message log')):
            self.refusal = Mock(status_code=400, json=Mock(return_value={'errors': [error]}))
            with self.subTest(code=error['code']), self.assertRaisesRegex(ValidationError, text), \
                    self.env.cr.savepoint():
                self.Messages.send('+12025550137', 'Pool', telnyx_pool=True)

    def test_unrelated_pool_response_cannot_confirm_dispatch(self):
        self.ready()
        self.receipt['to'] = [{'phone_number': '+12025550138', 'status': 'queued'}]
        with self.assertRaisesRegex(ValidationError, 'Unconfirmed'):
            self.Messages.send('+12025550137', 'Wrong receipt', telnyx_pool=True)
        self.assertEqual(len(self.writes), 1)
        self.assertFalse(self.Messages.sudo().search([('message_sid', '=', 'pooled-msg')]))

    def test_masked_recipient_check_keeps_only_the_existing_prefix(self):
        profile = self.ready()
        profile.mask_local = True
        self.Messages.send('+12025550137', 'Test', telnyx_pool=True)
        row = self.Messages.sudo().search([('message_sid', '=', 'pooled-msg')])
        target = {'phone_number': '+13035550137', 'status': 'delivery_failed'}
        payload = {'id': row.message_sid, 'messaging_profile_id': profile.profile_sid, 'to': target,
                   'errors': [{'code': '40199', 'title': 'Recipient ending in 0137'}]}
        event = {'data': {'event_type': 'message.finalized', 'payload': payload}}
        self.webhook._telnyx_receive(event)
        self.assertEqual(row.status, 'sent')
        target['phone_number'] = '+12025550137'
        self.webhook._telnyx_receive(event)
        self.assertEqual((row.status, row.to_number), ('failed', '+1202555****'))
        self.assertNotIn('0137', row.error_message or '')
        target['status'] = 'delivered'
        self.webhook._telnyx_receive(event)
        self.assertEqual(row.status, 'failed')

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
                type(self.Messages), '_telnyx_client_send', return_value=SimpleNamespace(id='outbound-private')):
            self.Messages.send(partner.phone, 'Body', partner.id, 'res.partner', self.number.phone_number)
            self.webhook._telnyx_receive({'data': {'event_type': 'message.received', 'payload': self.inbox}})
            lookup.assert_not_called()
        rows = self.Messages.search([('message_sid', 'in', ['inbound-profile', 'outbound-private'])])
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows.sudo().filtered('telnyx_received_id').mapped('telnyx_received_id'), ['inbound-profile'])
        for receipt in rows:
            self.assertTrue(receipt.telnyx_masked)
            self.assertIn('+1202555****', (receipt.from_number, receipt.to_number))
            self.assertFalse(receipt.body or receipt.partner or receipt.res_id or receipt.media_url)
            with self.assertRaises(ValidationError):
                receipt.action_retry()
        self.assertFalse(self.writes)

    def test_delayed_inbound_keeps_the_original_profile_mask_after_switch(self):
        profile = self.open()
        profile.mask_local = True
        self.settings.set_param('telnyx_messaging_profile_id', 'replacement')
        with patch.object(type(self.env['res.partner']), 'get_partner_by_number') as lookup:
            self.webhook._telnyx_receive({'data': {'event_type': 'message.received', 'payload': self.inbox}})
            lookup.assert_not_called()
        receipt = self.Messages.sudo().search([('message_sid', '=', self.inbox['id'])]).ensure_one()
        self.assertTrue(receipt.telnyx_masked)
        self.assertEqual(receipt.telnyx_sms_profile_sid, profile.profile_sid)
        self.assertEqual(receipt.from_number, '+1202555****')
        self.assertFalse(receipt.body or receipt.partner or receipt.res_id)

    def test_carrier_redacted_inbound_never_creates_a_contact_even_before_review(self):
        self.inbox['from']['phone_number'] = '+1202555****'
        with patch.object(type(self.env['res.partner']), 'get_partner_by_number') as lookup:
            self.webhook._telnyx_receive({'data': {'event_type': 'message.received', 'payload': self.inbox}})
            lookup.assert_not_called()
        self.assertTrue(self.Messages.search([('message_sid', '=', self.inbox['id'])]).telnyx_masked)

    def _us_report(self, row, stage='MNO_PROVISIONED', assignment='ASSIGNED', mapping='ADDED', identity='VERIFIED',
                   mismatch=False):
        brand = {'brandId': 'brand-1', 'identityStatus': identity, 'status': 'OK',
                 'email': 'hidden@example.test', 'companyName': 'Company', 'tcrBrandId': 'B123456'}
        campaign = {'brandId': 'brand-1', 'campaignId': 'campaign-1', 'tcrCampaignId': 'C123456',
                    'status': 'ACTIVE', 'campaignStatus': stage, 'sample1': 'Private example'}
        phone = {'phoneNumber': self.number.phone_number, 'campaignId': 'campaign-1',
                 'brandId': 'brand-1', 'assignmentStatus': assignment,
                 'attNumberMappingStatus': 'ADDED', 'tmobileNumberMappingStatus': mapping,
                 'nonTmobileNumberMappingStatus': 'ADDED', 'failureReasons': 'Private submission notes'}
        self.line.update(type='longcode', country_code='US')

        def api(method, path, **kwargs):
            self.assertEqual(method, 'GET')
            params = kwargs['params']
            if path == '10dlc/brand':
                page = params['page']
                items = [brand] if page == 1 else [dict(brand, brandId='brand-2', tcrBrandId='B234567')]
                return {'records': items, 'page': page, 'totalRecords': 2 if not mismatch else 3}
            if path == '10dlc/campaign':
                items = [campaign] if params['brandId'] == 'brand-1' else []
            elif path == '10dlc/phone_number_campaigns':
                items = [phone]
            else:
                return self.provider(method, path, **kwargs)
            return {'records': items, 'page': 1, 'totalRecords': len(items)}

        with patch.object(Settings, '_telnyx_api_request', side_effect=api):
            row.action_check_ten_dlc()
        return row.ten_dlc_data['lines'][0]

    def test_ten_dlc_separates_lifecycle_and_carrier_mapping(self):
        row = self.open()
        line = self._us_report(row)
        self.assertFalse(line['advice'])
        self.assertEqual(line['campaign'], 'C123456')
        self.assertEqual(len(row.ten_dlc_data['brands']), 2)
        self.assertIn('Checks passed', row.ten_dlc_report)
        self.assertNotIn('Private', str(row.ten_dlc_data))
        self.assertNotIn('hidden@example.test', str(row.ten_dlc_data))
        self.assertIn('identity', self._us_report(row, identity='UNVERIFIED')['advice'])
        self.assertIn('provisioning', self._us_report(row, stage='MNO_PENDING')['advice'])
        self.assertIn('suspension', self._us_report(row, stage='TCR_SUSPENDED')['advice'])
        self.assertIn('rejection', self._us_report(row, stage='MNO_REJECTED')['advice'])
        self.assertIn('failed', self._us_report(row, assignment='FAILED_ASSIGNMENT')['advice'])
        self.assertIn('mapping failed', self._us_report(row, mapping='FAILED')['advice'])
        self.assertIn('pending', self._us_report(row, mapping='PENDING')['advice'])
        self.assertFalse(self.writes)

    def test_ten_dlc_includes_both_sdk_long_code_types(self):
        from telnyx.types.shared.phone_number_with_messaging_settings import PhoneNumberWithMessagingSettings
        from ..models.ten_dlc import get_report

        inventory = {kind: PhoneNumberWithMessagingSettings(
            type=kind, country_code='US', phone_number=f'+1202555012{i}').to_dict()
            for i, kind in enumerate(('long-code', 'longcode', 'toll-free', 'short-code'))}
        empty = {'records': [], 'page': 1, 'totalRecords': 0}
        with patch.object(Settings, '_telnyx_api_request', return_value=empty), patch.object(
                type(self.settings), '_telnyx_inventory', return_value=inventory):
            report = get_report(self.settings, 'ordinary')
        self.assertEqual([line['number'] for line in report['lines']], ['+12025550120', '+12025550121'])
        self.assertTrue(all(line['status'] == 'UNASSIGNED' for line in report['lines']))

    def test_ten_dlc_preserves_previous_report_if_partial_or_unauthorized(self):
        row = self.open()
        self._us_report(row)
        saved = deepcopy(row.ten_dlc_data)
        checked = row.ten_dlc_checked_at
        empty = {'records': [], 'page': 1, 'totalRecords': 0, 'errors': ['unavailable']}
        with patch.object(Settings, '_telnyx_api_request', return_value=empty), \
                patch.object(type(self.settings), '_telnyx_inventory', return_value={}):
            with self.assertRaises(UserError):
                row.action_check_ten_dlc()
        self.assertEqual(row.ten_dlc_data, saved)
        self.assertEqual(row.ten_dlc_checked_at, checked)
        with self.assertRaises(UserError):
            self._us_report(row, mismatch=True)
        self.assertEqual(row.ten_dlc_data, saved)
        with self.assertRaises(AccessError):
            row.with_user(self.user).action_check_ten_dlc()
        with self.assertRaises(AccessError):
            row.write({'ten_dlc_data': {}})

    def test_sms_receipt_reports_10dlc_rejection_without_raw_carrier_detail(self):
        row = self.Messages.sudo().create({'message_sid': '10dlc-fail', 'message_type': 'sms',
                                          'from_number': self.number.phone_number, 'to_number': '+12025550137'})
        self.webhook._telnyx_receive({'data': {'event_type': 'message.finalized', 'payload': {
            'id': row.message_sid, 'to': [{'status': 'delivery_failed'}],
            'errors': [{'code': '40010', 'title': 'Private carrier detail'}]}}})
        self.assertEqual(row.status, 'failed')
        self.assertIn('10DLC', row.error_message)
        self.assertNotIn('Private', row.error_message)

    def test_device_check_binds_agent_and_recipient_and_clears_on_edit(self):
        agent = self.env['connect.telnyx.rcs_agent'].create({
            'agent_id': 'example@rbm.goog', 'agent_name': 'Workshop', 'enabled': True, 'profile_id': 'ordinary-check'})
        wizard = self.env['connect.telnyx.rcs_composer'].with_user(self.user).create({
            'rcs_agent_id': agent.id, 'phone': '+12025550137', 'body': 'Hello', 'capability': 'card'})
        self.assertFalse(wizard.capability)
        data = {'features': ['RICHCARD_STANDALONE'], 'phone_number': wizard.phone,
                'agent_id': agent.agent_id, 'status': 'Success'}
        with patch.object(Settings, '_telnyx_api_request', return_value={'data': data}) as check:
            wizard.action_check_device()
            self.assertEqual(wizard.capability, 'card')
            self.assertEqual(check.call_args.args, (
                'GET', 'messaging/rcs/capabilities/example%40rbm.goog/%2B12025550137'))
            self.assertEqual(agent._device_mode(wizard.phone, carousel=True), 'text')
            data['features'] = ['RICHCARD_CAROUSEL']
            self.assertEqual(agent._device_mode(wizard.phone, carousel=True), 'carousel')
            self.assertEqual(agent._device_mode(wizard.phone), 'text')
            data['features'] = ['RICHCARD_STANDALONE']
            wizard.phone = '+12025550138'
            self.assertFalse(wizard.capability)
            wizard.action_check_device()
            self.assertEqual(wizard.capability, 'unknown')
            data.update(phone_number=wizard.phone, features=['GENERIC_RCS_FEATURE'])
            self.assertEqual(agent._device_mode(wizard.phone), 'text')
            data.update(features=None, status='RCS is disabled or agent is not provisioned for the carrier')
            self.assertEqual(agent._device_mode(wizard.phone), 'sms')
            check.side_effect = ValidationError('Temporary failure')
            self.assertEqual(agent._device_mode(wizard.phone), 'unknown')
        with self.assertRaises(ValidationError):
            wizard.write({'capability': 'sms'})

    def test_device_check_before_composing_and_unsaved_route_changes(self):
        agent, other = self.env['connect.telnyx.rcs_agent'].create([
            {'agent_id': name, 'agent_name': name, 'enabled': True, 'profile_id': 'ordinary-check'}
            for name in ('workshop', 'sales')])
        form = Form(self.env['connect.telnyx.rcs_composer'].with_user(self.user))
        form.rcs_agent_id = agent
        form.phone = '+12025550137'
        form.sms_fallback = True
        form.sms_fallback_from = False
        wizard = form.save()
        with patch.object(Settings, '_telnyx_api_request', return_value={
                'data': {'features': ['RICHCARD_STANDALONE']}}) as check:
            wizard.action_check_device()
            for field, value in (('phone', '+12025550138'), ('rcs_agent_id', other)):
                draft = Form(wizard)
                self.assertEqual(draft.capability, 'card')
                self.assertTrue(draft.checked_at)
                setattr(draft, field, value)
                self.assertFalse(draft.capability)
                self.assertFalse(draft.checked_at)
                self.assertEqual(wizard.capability, 'card')
            check.assert_called_once()
        with patch.object(type(agent), 'send_rcs') as send:
            with self.assertRaisesRegex(ValidationError, 'Message body'):
                wizard.action_send_rcs()
            wizard.body = '   '
            with self.assertRaisesRegex(ValidationError, 'Message body'):
                wizard.action_send_rcs()
            wizard.body = 'Hello'
            with self.assertRaisesRegex(ValidationError, 'fallback sender'):
                wizard.action_send_rcs()
            wizard.sms_fallback = False
            wizard.action_send_rcs()
            send.assert_called_once()
            self.assertIsNone(send.call_args.kwargs['sms_fallback_from'])

    def test_rcs_sms_fallback_checks_optout_and_masking(self):
        profile = self.open()
        agent = self.env['connect.telnyx.rcs_agent'].create({
            'agent_id': 'rbm-test', 'agent_name': 'Workshop', 'enabled': True, 'profile_id': 'ordinary-check'})
        phone, sender = '+12025550137', self.number.phone_number
        self.assertEqual(agent._check_fallback(phone, sender), profile.profile_sid)
        profile.mask_local = True
        with self.assertRaises(ValidationError):
            agent._check_fallback(phone, sender)
        profile.mask_local = False
        receive_subscription(self.env, profile=profile.profile_sid, sender=sender)
        with patch.object(Settings, '_get_telnyx_client') as api:
            with self.assertRaisesRegex(ValidationError, 'opted out'):
                agent.with_user(self.user).send_rcs(phone, 'Test', sms_fallback_from=sender)
            api.assert_not_called()
