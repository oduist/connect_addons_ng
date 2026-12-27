from odoo.addons.connect import compat
from datetime import timedelta
from unittest.mock import patch

from odoo.addons.connect.system_parameters import set_system_param
from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged

from ..models.messaging_service import MEMBER, SERVICE
from ..models.twilio_api import TwilioTransport
from .common import TwilioTestCommon
from .service_http import ACCOUNT, AI, DEST, OTHER, PN, PREFIX, SC, SERVICE as MG, XE, ServiceHTTP


class ServiceCommon(TwilioTestCommon):
    http = ServiceHTTP

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].search([], limit=1)
        cls.settings.write({'account_sid': ACCOUNT, 'auth_token': 'fixture', 'twilio_region': 'us1',
                            'twilio_edge': 'ashburn', 'twilio_verify_requests': True, 'twilio_allow_routing': True,
                            'twilio_manage_services': True, 'twilio_service_lookup': MG,
                            'twilio_message_service_sid': False, 'twilio_service_query': False})
        set_system_param(cls.env, 'connect.api_url', 'https://site.example.org/')
        cls.settings.write({'api_fallback_url': False, 'twilio_message_fallback_url': False})
        cls.settings.invalidate_model(['api_url', 'api_fallback_url'])
        cls.operator = new_test_user(cls.env, login='pooloperator', groups='base.group_user,connect.group_user')
        cls.manager = new_test_user(cls.env, login='poolmanager', groups='base.group_user,connect.group_admin')

    def setUp(self):
        super().setUp()
        self.api = self.http()
        self.startPatcher(patch.object(TwilioTransport, 'request', side_effect=self.api))

    def link(self, pool=False):
        result = self.settings.action_twilio_link_service()
        self.service = self.env[SERVICE].browse(result['res_id'])
        if pool:
            self.service.action_read_pool()
        return self.service

    def apply(self, revision=None):
        return self.service.with_context(twilio_review_revision=revision or self.service.review_revision
                                         ).action_apply_service()

    def change(self, kind, **values):
        self.service.write(dict(values, operation=kind))
        self.service.action_review_service()
        self.assertTrue(self.service.review_revision)
        self.apply()


@tagged('at_install', '-post_install')
class TestMessagingService(ServiceCommon):

    def test_inventory_and_link_are_read_only(self):
        self.settings.twilio_manage_services = False
        self.settings.action_twilio_service_inventory()
        self.assertIn(MG, self.settings.twilio_service_inventory)
        self.assertIn(SC, self.settings.twilio_service_inventory)
        for query, key in [(PN, 'SenderSidQuery'), ('Care', 'FriendlyNameQuery')]:
            self.settings.twilio_service_query = query
            self.settings.action_twilio_service_inventory()
            self.assertEqual(self.api.calls[-1][-1][key], query)
        record = self.link(pool=True)
        self.assertEqual(self.link(), record)
        self.assertEqual(record.account_sid, ACCOUNT)
        self.assertFalse(record.created_here)
        self.assertEqual(len(record.sender_ids), 5)
        self.assertIn('other.example.org', record.route_summary)
        self.assertNotIn('private', record.route_summary)
        for member in record.sender_ids:
            member.action_read_sender()
            self.assertTrue(member.present)
        record.friendly_name = 'Locally edited'
        record.action_review_service()
        with self.assertRaises(UserError):
            self.apply()
        record.action_read_service()
        self.assertEqual(record.friendly_name, 'Customer care')
        self.assertFalse(self.api.changes)

    def test_connect_user_has_no_direct_or_action_access(self):
        service = self.link(pool=True)
        for record in (service, service.sender_ids[:1]):
            user = record.with_user(self.operator)
            for operation in ('read', 'create', 'write', 'unlink'):
                self.assertFalse(compat.has_access(user, operation))
            with self.assertRaises(AccessError):
                user.read(['id', 'sid'])
        for action in (service.with_user(self.operator).action_read_service,
                       service.with_user(self.operator).action_review_service,
                       service.sender_ids[:1].with_user(self.operator).action_read_sender,
                       self.settings.with_user(self.operator).action_twilio_service_inventory):
            with self.assertRaises(AccessError):
                action()
        self.assertFalse(self.api.changes)

    def test_cannot_inject_or_copy_remote_bindings(self):
        with self.assertRaises(AccessError):
            self.env[SERVICE].with_context(default_sid=MG).create({'friendly_name': 'Invalid'})
        service = self.link(pool=True)
        with self.assertRaises(AccessError):
            service.write({'created_here': True})
        with self.assertRaises(AccessError):
            service.sender_ids[:1].write({'address': 'Unverified'})
        with self.assertRaises(AccessError):
            self.env[MEMBER].create({'service_id': service.id, 'sid': PN})
        with self.assertRaises(UserError):
            service.unlink()
        self.assertFalse(self.api.changes)

    def test_create_change_options_and_delete_empty_service(self):
        self.api.pool.clear()
        self.service = self.env[SERVICE].create({'friendly_name': 'Local service'})
        self.change('options')
        self.assertEqual(self.service.sid, MG)
        self.assertTrue(self.service.created_here)
        method, path, body = self.api.changes[0]
        self.assertEqual((method, path), ('POST', '/v1/Services'))
        self.assertEqual(body['UseInboundWebhookOnNumber'], 'true')
        self.assertNotIn('InboundRequestUrl', body)
        self.change('options', validity_period=750, sticky_sender=False, usecase='marketing',
                    smart_encoding=True, area_code_geomatch=False, friendly_name='Orders', mms_converter=True)
        self.assertEqual(set(self.api.changes[-1][-1]), {
            'ValidityPeriod', 'StickySender', 'SmartEncoding', 'AreaCodeGeomatch', 'Usecase', 'FriendlyName',
            'MmsConverter'})
        self.api.pool.add('PhoneNumbers')
        self.service.operation = 'delete'
        with self.assertRaises(UserError):
            self.service.action_review_service()
        self.api.pool.clear()
        self.api.service['us_app_to_person_registered'] = True
        with self.assertRaises(UserError):
            self.service.action_review_service()
        self.api.service['us_app_to_person_registered'] = False
        self.change('delete')
        self.assertFalse(self.service.sid)
        self.assertEqual(self.api.changes[-1][:2], ('DELETE', '/v1/Services/' + MG))

    def test_ownership_expiry_and_stale_review(self):
        service = self.link()
        service.friendly_name = 'New name'
        service.action_review_service()
        saved = service.review_revision
        with self.assertRaises(UserError):
            service.action_apply_service()
        with self.assertRaises(UserError):
            service.with_user(self.manager).with_context(twilio_review_revision=saved).action_apply_service()
        with patch.object(fields.Datetime, 'now', return_value=service.review_checked + timedelta(minutes=16)):
            with self.assertRaises(UserError):
                self.apply()
        self.api.service['status_callback'] = 'https://other.example.org/changed'
        with self.assertRaises(UserError):
            self.apply()
        service.sticky_sender = False
        self.assertFalse(service.review_revision)
        with self.assertRaises(UserError):
            self.apply(saved)
        self.api.service['account_sid'] = OTHER
        with self.assertRaises(UserError):
            service.action_read_service()
        self.settings.account_sid = OTHER
        with self.assertRaises(ValidationError):
            service.action_read_pool()
        self.assertFalse(self.api.changes)

    def test_preview_remains_available_with_publication_disabled(self):
        record = self.link()
        self.settings.twilio_manage_services = False
        record.write({'operation': 'routing', 'publish_status': True})
        record.action_review_service()
        self.assertIn('status_callback', record.review_preview)
        self.assertIn('Preview only', record.review_blocker)
        self.assertIn('another administrator', record.with_user(self.manager).review_blocker)
        with self.assertRaises(UserError):
            self.apply()
        self.assertFalse(self.api.changes)
        self.settings.twilio_manage_services = True
        compat.invalidate_recordset(record, ['review_blocker'])
        self.assertFalse(record.review_blocker)
        with patch.object(fields.Datetime, 'now', return_value=record.review_checked + timedelta(minutes=16)):
            compat.invalidate_recordset(record, ['review_blocker'])
            self.assertIn('expired', record.review_blocker)

    def test_partial_read_preserves_pool_and_rejects_foreign_members(self):
        service = self.link(pool=True)
        self.api.pool.remove('PhoneNumbers')
        self.api.failure = '/v1/Services/%s/ShortCodes' % MG
        with self.assertRaisesRegex(UserError, '20403') as caught:
            service.action_read_pool()
        self.assertNotIn('private response', str(caught.exception))
        self.assertTrue(all(service.sender_ids.mapped('present')))
        service.pool_filter = 'phone'
        service.action_read_pool()
        self.assertEqual(service.sender_ids.filtered(lambda m: not m.present).sid, PN)
        self.api.members['ChannelSenders']['messaging_service_sid'] = 'MG' + '9' * 32
        service.pool_filter = 'channel'
        with self.assertRaises(UserError):
            service.action_read_pool()
        self.assertFalse(self.api.changes)

    def test_remove_and_add_all_memberships_by_their_exact_sid(self):
        record = self.link(pool=True)
        for member in record.sender_ids:
            sid, kind = member.sid, member.kind
            self.change('remove', selected_sender=member.id)
            method, path, _ = self.api.changes[-1]
            self.assertEqual(method, 'DELETE')
            self.assertTrue(path.startswith('/v1/Services/%s/' % MG) and path.endswith('/' + sid))
            self.assertFalse(member.present)
            options = {'add_kind': kind, 'add_sid': sid}
            if kind in ('alpha', 'destination'):
                options['add_alpha'] = member.address
            if kind == 'destination':
                options['add_country'] = self.env.ref('base.uk').id
            self.change('add', **options)
            self.assertTrue(member.present)
            self.assertEqual(self.api.changes[-1][1], path.rsplit('/', 1)[0])
            self.assertEqual(self.api.changes[-1][2], {
                AI: {'AlphaSender': 'Connect'}, DEST: {'AlphaSender': 'Support', 'IsoCountryCode': 'GB'},
                PN: {'PhoneNumberSid': PN}, SC: {'ShortCodeSid': SC}, XE: {'Sid': XE}}[sid])
        self.assertEqual(len(record.sender_ids), 5)
        self.assertEqual(len(self.api.changes), 10)

    def test_refuse_transfer_and_forged_sender(self):
        service = self.link(pool=True)
        service.write({'operation': 'add', 'add_kind': 'phone', 'add_sid': PN})
        with self.assertRaises(UserError):
            service.action_review_service()
        self.api.pool.clear()
        service.action_review_service()
        self.api.other_owner = True
        with self.assertRaises(UserError):
            self.apply()
        self.api.other_owner = False
        self.api.phone['account_sid'] = OTHER
        with self.assertRaises(UserError):
            service.action_review_service()
        for options in [dict(add_sid=SC), dict(add_kind='alpha', add_alpha='12345'),
                        dict(add_kind='destination', add_alpha='Bad*Char')]:
            service.write(options)
            with self.assertRaises(ValidationError):
                service.action_review_service()
        self.assertFalse(self.api.changes)

    def test_routes_are_separate_and_recheck_members_at_publication(self):
        record = self.link(pool=True)
        code = record.sender_ids.filtered(lambda m: m.sid == SC)
        self.change('short_route', selected_sender=code.id)
        self.assertEqual(self.api.changes[-1][1], PREFIX + '/SMS/ShortCodes/' + SC + '.json')
        self.assertEqual(set(self.api.changes[-1][2]), {'SmsUrl', 'SmsMethod'})
        self.settings.twilio_allow_routing = False
        record.write({'operation': 'routing', 'inbound_mode': 'connect', 'publish_status': True})
        with self.assertRaises(UserError):
            record.action_review_service()
        self.settings.twilio_allow_routing = True
        record.action_review_service()
        self.assertNotIn('hidden=', record.review_preview)
        self.api.pool.remove('PhoneNumbers')
        with self.assertRaises(UserError):
            self.apply()
        self.assertEqual(len(self.api.changes), 1)
        self.change('routing')
        self.assertEqual(set(self.api.changes[-1][2]), {
            'UseInboundWebhookOnNumber', 'InboundRequestUrl', 'InboundMethod', 'StatusCallback'})
        self.assertIn('/twilio/webhook/message_status', self.api.changes[-1][2]['StatusCallback'])
        self.change('routing', inbound_mode='number', publish_status=False)
        self.assertEqual(self.api.changes[-1][2], {'UseInboundWebhookOnNumber': 'true'})

    def test_status_only_keeps_an_external_shared_route(self):
        existing = 'https://external.example.org/private?token=hidden'
        self.api.service.update(use_inbound_webhook_on_number=False, fallback_url=existing)
        record = self.link()
        self.assertEqual(record.inbound_mode, 'keep')
        self.assertNotIn('private', record.route_summary)
        self.change('routing', publish_status=True)
        self.assertEqual(set(self.api.changes[-1][2]), {'StatusCallback'})
        self.assertEqual(self.api.service['fallback_url'], existing)
        self.assertEqual(self.api.service['inbound_method'], 'GET')
        self.assertFalse(record.publish_status)
        self.assertEqual(record.inbound_mode, 'keep')
        with self.assertRaises(ValidationError):
            record.action_review_service()

    def test_existing_fallback_requires_the_same_explicit_decision_on_apply(self):
        record = self.link(pool=True)
        self.api.service['fallback_url'] = 'https://fallback.example.org/sms?private=1'
        record.write({'operation': 'routing', 'inbound_mode': 'connect'})
        with self.assertRaisesRegex(ValidationError, 'fallback.example.org') as caught:
            record.action_review_service()
        self.assertNotIn('private', str(caught.exception))
        record.keep_fallback = True
        record.action_review_service()
        self.assertIn('fallback.example.org', record.review_preview)
        self.assertNotIn('private', record.review_preview)
        self.api.service['fallback_url'] += '2'
        with self.assertRaises(UserError):
            self.apply()
        self.assertFalse(self.api.changes)
        self.change('routing')
        self.assertNotIn('FallbackUrl', self.api.changes[-1][2])
        self.assertFalse(record.keep_fallback)
        code = record.sender_ids.filtered(lambda m: m.sid == SC)
        self.api.short['sms_fallback_url'] = 'https://short.example.org/token'
        self.api.service['use_inbound_webhook_on_number'] = True
        record.write({'operation': 'short_route', 'selected_sender': code.id})
        with self.assertRaisesRegex(ValidationError, 'short.example.org'):
            record.action_review_service()
        record.keep_fallback = True
        record.operation = 'options'
        self.assertFalse(record.keep_fallback)

    def test_configured_fallback_is_reviewed_for_service_and_short_code(self):
        self.settings.twilio_message_fallback_url = 'https://backup.example.org/'
        record = self.link(pool=True)
        code = record.sender_ids.filtered(lambda m: m.sid == SC)
        self.api.short.update(sms_fallback_url='https://old.example.org/private', api_version='2008-08-01')
        record.write({'operation': 'short_route', 'selected_sender': code.id})
        with self.assertRaisesRegex(ValidationError, '2010-04-01'):
            record.action_review_service()
        self.change('short_route', short_current_api=True)
        short = self.api.changes[-1][2]
        self.assertEqual(set(short), {'ApiVersion', 'SmsUrl', 'SmsMethod', 'SmsFallbackUrl', 'SmsFallbackMethod'})
        self.assertEqual(short['ApiVersion'], '2010-04-01')
        self.assertFalse(record.short_current_api)
        self.change('routing', inbound_mode='connect')
        service = self.api.changes[-1][2]
        for kind, prefix in ((short, 'Sms'), (service, '')):
            self.assertEqual(kind[prefix + 'FallbackMethod'], 'POST')
            self.assertEqual(kind[prefix + 'FallbackUrl'], 'https://backup.example.org/twilio/webhook/message#e=ashburn')
        self.assertNotIn('StatusCallback', service)

    def test_fallback_is_validated_scoped_and_reset_when_switching_accounts(self):
        service = self.link()
        service.write({'operation': 'routing', 'inbound_mode': 'connect'})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self.settings.twilio_message_fallback_url = 'https://backup.example.org/path?secret=1'
        self.settings.api_fallback_url = 'https://shared.example.org/'
        service.action_review_service()
        self.assertIn('shared.example.org', service.review_preview)
        self.settings.twilio_message_fallback_url = 'https://messages.example.org/'
        with self.assertRaises(UserError):
            self.apply()
        self.assertFalse(self.api.changes)
        self.assertEqual(self.settings.api_fallback_url, 'https://shared.example.org/')
        service.action_review_service()
        self.assertIn('messages.example.org', service.review_preview)
        self.settings.account_sid = OTHER
        self.assertFalse(self.settings.twilio_message_fallback_url)
        self.assertEqual(self.settings.api_fallback_url, 'https://shared.example.org/')

    def test_short_code_search_and_rename_leave_routing_untouched(self):
        self.settings.write({'twilio_short_code_filter': '44220', 'twilio_short_label_filter': 'Orders'})
        with self.assertRaises(AccessError):
            self.settings.with_user(self.operator).action_twilio_short_inventory()
        self.settings.action_twilio_short_inventory()
        self.assertIn('44220', self.settings.twilio_service_inventory)
        self.assertIn('Short codes found · 1', self.settings.twilio_service_inventory)
        self.assertEqual(self.api.calls[-1][3], {'PageSize': 50, 'ShortCode': '44220', 'FriendlyName': 'Orders'})
        self.settings.twilio_short_code_filter = 'bad'
        with self.assertRaises(ValidationError):
            self.settings.action_twilio_short_inventory()
        record = self.link(pool=True)
        code = record.sender_ids.filtered(lambda m: m.sid == SC)
        self.settings.twilio_allow_routing = False
        self.api.service['use_inbound_webhook_on_number'] = False
        record.write({'operation': 'short_name', 'selected_sender': code.id})
        with self.assertRaises(ValidationError):
            record.action_review_service()
        self.change('short_name', short_label=' Customer orders ')
        self.assertEqual(self.api.changes[-1][2], {'FriendlyName': 'Customer orders'})
        self.assertFalse(record.short_label)
        self.assertTrue(self.api.short['sms_url'].endswith('?private'))

    def test_country_read_is_scoped_and_never_used_for_pool_review(self):
        record = self.link(pool=True)
        uk = record.sender_ids.filtered(lambda m: m.sid == DEST)
        self.assertEqual(uk.country, 'GB')
        record.write({'pool_filter': 'destination', 'pool_country': self.env.ref('base.fr').id})
        # A nonconforming response must not change any memberships.
        with self.assertRaisesRegex(UserError, 'outside the requested country'):
            record.action_read_pool()
        self.assertEqual(self.api.calls[-1][3]['IsoCountryCode'], 'FR')
        self.api.pool.remove('DestinationAlphaSenders')
        record.action_read_pool()
        self.assertTrue(uk.present)
        record.pool_country = self.env.ref('base.uk').id
        record.action_read_pool()
        self.assertFalse(uk.present)
        record.write({'operation': 'routing', 'publish_status': True})
        record.action_review_service()
        read = [params for method, path, body, params in self.api.calls if path.endswith('/DestinationAlphaSenders')]
        self.assertNotIn('IsoCountryCode', read[-1])
        self.assertFalse(self.api.changes)

    def test_link_does_not_confer_ownership_and_unlink_is_local(self):
        service = self.link(pool=True)
        self.api.pool.clear()
        service.operation = 'delete'
        with self.assertRaises(UserError):
            service.action_review_service()
        self.settings.twilio_message_service_sid = MG
        with self.assertRaises(UserError):
            service.action_unlink_service()
        self.settings.twilio_message_service_sid = False
        service.action_unlink_service()
        self.assertFalse(service.sid or service.sender_ids)
        service.unlink()
        self.assertFalse(self.api.changes)
