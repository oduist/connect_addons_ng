from unittest.mock import patch
from uuid import uuid4

from odoo.addons.connect.system_parameters import set_system_param
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged

from .byoc_http import CarrierHTTP, key
from .common import TwilioTestCommon
from ..models.byoc import ROUTE, TARGET
from ..models.byoc_api import KINDS
from ..models.twilio_api import TwilioTransport


def activate(env, sid):
    rec = env[ROUTE].create(dict(kind='trunk', name='Carrier', lookup=sid))
    rec.action_refresh()
    rec.write(dict(operation='activate', reference='Network 54'))
    rec.action_review()
    rec.with_context(twilio_review_revision=rec.review_revision).action_apply()
    return rec


@tagged('at_install', '-post_install')
class TestByoc(TwilioTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.account = key('AC')
        cls.settings = cls.env['connect.settings'].search([], limit=1)
        cls.settings.write(dict(account_sid=cls.account, auth_token=uuid4().hex, twilio_verify_requests=True,
                                twilio_signature_mode='token', twilio_region='us1'))
        cls.settings.write(dict(twilio_allow_routing=True, twilio_manage_byoc=True,
                                api_fallback_url='https://alternate.example.org/'))
        set_system_param(cls.env, 'connect.api_url', 'https://calls.example.org/')
        cls.settings.invalidate_model(['api_url'])
        cls.operator = new_test_user(cls.env, login='carrier-reader', groups='base.group_user,connect.group_user')

    def setUp(self):
        super().setUp()
        self.api = CarrierHTTP(self.account)
        self.startPatcher(patch.object(TwilioTransport, 'request', side_effect=self.api))

    def _draft(self, kind, name='New route', **inputs):
        return self.env[ROUTE].create(dict(kind=kind, name=name, **inputs))

    def _review(self, rec, operation='save', **inputs):
        rec.write(dict(operation=operation, reference='Review 105', **inputs))
        rec.action_review()
        return rec.with_context(twilio_review_revision=rec.review_revision)

    def _apply(self, rec, operation='save', **inputs):
        self._review(rec, operation, **inputs).action_apply()
        self.assertIn(rec.state, ('linked', 'removed'), rec.result)
        return rec

    def _policy(self):
        rec = self._apply(self._draft('policy'))
        self._apply(rec, 'add', target_name='Gateway', target_uri='sip:gateway.example.org:5061;transport=tls',
                    priority=0, weight=40, target_enabled=True)
        return rec

    def test_operator_and_webhook_excluded_from_carrier_resources(self):
        rec = self._draft('policy')
        for user in (self.operator, self.env.ref('connect.user_connect_webhook')):
            for model in (ROUTE, TARGET):
                for right in ('read', 'write', 'create', 'unlink'):
                    with self.assertRaises(AccessError):
                        self.env[model].with_user(user).check_access(right)
            for op in ('list', 'refresh', 'review', 'apply'):
                with self.assertRaises(AccessError):
                    getattr(rec.with_user(user), 'action_' + op)()
            self.assertFalse(self.settings.with_user(user).get_param('twilio_byoc_route_id'))
        with self.assertRaises(AccessError):
            rec.sid = key('NY')
        with self.assertRaises(AccessError):
            self.settings.twilio_byoc_route_id = rec
        self.assertFalse(self.api.calls)

    def test_duplicate_is_a_local_draft(self):
        rec = self._policy()
        self.api.calls.clear()
        copied = rec.copy()
        # Odoo 20 marks the name of a duplicated record.
        self.assertEqual((copied.state, copied.region, copied.name), ('draft', 'us1', rec.name + ' (copy)'))
        self.assertFalse(copied.sid or copied.target_ids or copied.created_here)
        self.assertFalse(self.api.calls)

    def test_trunk_application_cannot_be_detached(self):
        app = self.env['connect.twilio.twiml'].with_context(twilio_local_draft=True).create({'name': 'Carrier'})
        self._draft('trunk', application_id=app.id)
        with self.assertRaises(UserError):
            app.action_twilio_detach()

    def test_policy_and_targets_lifecycle(self):
        rec = self._policy()
        self.assertEqual(rec.target_ids.priority, 0)
        self._apply(rec, name='Office route')
        self.assertEqual(self.api.rows('ConnectionPolicies')[rec.sid]['friendly_name'], 'Office route')
        sid = rec.target_ids.sid
        self._apply(rec, 'edit', target_id=rec.target_ids.id, target_name='Standby',
                    target_uri='sip:backup.example.org', priority=4, weight=65535, target_enabled=False)
        self.assertEqual(self.api.rows('Targets')[sid]['weight'], 65535)
        self.assertFalse(rec.target_ids.enabled)
        with self.assertRaises(ValidationError):
            self._review(rec, 'retire')
        self._apply(rec, 'remove', target_id=rec.target_ids.id)
        self.assertFalse(rec.target_ids)
        self._apply(rec, 'retire')
        self.assertFalse(self.api.rows('ConnectionPolicies'))

    def test_protect_last_enabled_target_and_linked_policy(self):
        policy = self._policy()
        self._apply(self._draft('trunk', policy_sid=policy.sid))
        with self.assertRaises(ValidationError):
            self._review(policy, 'remove', target_id=policy.target_ids.id)
        with self.assertRaises(ValidationError):
            self._review(policy, 'edit', target_id=policy.target_ids.id, target_name='Disabled',
                         target_uri='sip:test.example.org', target_enabled=False)
        self.assertEqual(len(self.api.changes), 3)

    def test_invalid_priorities_uris_and_weight_never_publish(self):
        rec = self._apply(self._draft('policy'))
        for uri, priority, weight in [('sips:box.example.org', 1, 5), ('sip:user:password@example.org', 1, 2),
                                      ('sip:box.example.org?unsafe', 1, 2), ('sip:a.example.org', 65536, 1),
                                      ('sip:box.example.org', 1, 0), ('sip:192.0.2.1:65536', 0, 10)]:
            with self.assertRaises(ValidationError):
                self._review(rec, 'add', target_uri=uri, target_name='Site', priority=priority, weight=weight)
        self.assertEqual(len(self.api.changes), 1)

    def test_import_never_replaces_foreign_urls_and_rename_omits_callbacks(self):
        _, _, sid = self.api.seed_trunk()
        rec = self._draft('trunk', lookup=sid)
        rec.action_refresh()
        self.assertIn('old.example.org', rec.current_hosts)
        self.assertNotIn('secret', rec.current_hosts)
        self.assertFalse(self.api.changes)
        self._apply(rec, name='Shared trunk')
        self.assertNotIn('VoiceUrl', self.api.changes[-1][2])
        self.assertNotIn('secret', rec.result)
        self.assertIn('secret', self.api.rows('ByocTrunks')[sid]['voice_url'])
        with self.assertRaises(ValidationError):
            self._review(rec, 'retire')
        rec.unlink()
        self.assertEqual(len(self.api.changes), 1)

    def test_callback_publication_cnam_charges_domain_and_activation_are_separate(self):
        policy = self._policy()
        app = self.env['connect.twilio.domain'].get_domain_app()
        rec = self._draft('trunk', policy_sid=policy.sid, cnam=True, application_id=app.id, publish_callbacks=True)
        with self.assertRaises(ValidationError):
            self._review(rec)
        self._apply(rec, confirm_fees=True)
        body = self.api.changes[-1][2]
        self.assertIn('/twilio/webhook/twiml/', body['VoiceUrl'])
        self.assertIn('alternate.example.org', body['VoiceFallbackUrl'])
        self.assertIn('/twilio/webhook/callstatus', body['StatusCallbackUrl'])
        self.assertFalse(self.settings.twilio_byoc_route_id)
        domain = self._apply(self._draft('domain', hostname='carrier.sip.twilio.com', trunk_sid=rec.sid))
        self.assertTrue(domain.secure)
        self._apply(domain, secure=False, name='Carrier B')
        self._apply(rec, domain_sid=domain.sid, publish_callbacks=True)
        self.assertEqual(self.api.changes[-1][2]['FromDomainSid'], domain.sid)
        with self.assertRaises(ValidationError):
            self._review(rec, 'retire')
        self._apply(rec, 'activate')
        self.assertEqual(self.settings.twilio_byoc_route_id, rec)
        self.assertFalse(self.settings._twilio_byoc('client:employee'))
        self.assertFalse(self.settings._twilio_byoc('whatsapp:+12025550144'))
        self.assertEqual(self.settings._twilio_byoc('+12025550144'), {'byoc': rec.sid})
        twiml = self.settings.get_external_call_route('+12025550144', '+12025550145', 'https://calls.example.org/s')
        self.assertIn('byoc="%s"' % rec.sid, str(twiml))
        self._apply(rec, 'deactivate')
        self.assertFalse(self.settings.twilio_byoc_route_id)

    def test_from_identity_on_creation_preserves_the_inbound_route(self):
        incoming = self._apply(self._draft('trunk'))
        domain = self._apply(self._draft('domain', hostname='origin.sip.twilio.com', trunk_sid=incoming.sid))
        outbound = self._draft('trunk', domain_sid=domain.sid)
        review = self._review(outbound)
        self.assertIn('origin.sip.twilio.com', review.review_preview)
        self.assertIn(incoming.sid, review.review_preview)
        review.action_apply()
        self.assertEqual(self.api.changes[-1][2]['FromDomainSid'], domain.sid)
        self.assertNotIn('VoiceUrl', self.api.changes[-1][2])
        self._apply(outbound, name='New label')
        self.assertEqual(self.api.rows('Domains')[domain.sid]['byoc_trunk_sid'], incoming.sid)
        self.assertEqual(self.api.rows('ByocTrunks')[outbound.sid]['from_domain_sid'], domain.sid)

    def test_local_recovery_does_not_clear_an_uncertain_remote_write(self):
        _, _, sid = self.api.seed_trunk()
        rec = activate(self.env, sid)
        self.api.timeout = True
        self._review(rec, name='Rename during outage').action_apply()
        self.assertEqual(rec.state, 'uncertain')
        with self.assertRaises(ValidationError):
            self.settings._twilio_byoc('+12025550144')
        calls = len(self.api.calls)
        with self.assertRaises(ValidationError):
            rec.operation = 'save'
        rec.reference = 'Return to default during outage'
        rec.action_review()
        with self.assertRaises(UserError):
            rec.action_apply()
        rec.with_context(twilio_review_revision=rec.review_revision).action_apply()
        self.assertFalse(self.settings.twilio_byoc_route_id)
        self.assertEqual(rec.state, 'uncertain')
        self.assertIn('Unconfirmed', rec.result)
        self.assertEqual(len(self.api.calls), calls)

    def test_rejected_change_keeps_the_active_trunk_in_service(self):
        _, _, sid = self.api.seed_trunk()
        rec = activate(self.env, sid)
        self.api.reject = (400, 20001)
        # Odoo 20 rolls this block back. The review is an earlier, committed request.
        reviewed = self._review(rec, name='South')
        with self.assertRaisesRegex(UserError, r'rejected the change \(20001\)') as error:
            reviewed.action_apply()
        self.assertNotIn('secret', str(error.exception))
        self.assertEqual((rec.state, rec.name), ('linked', 'South'))
        self.assertEqual(self.settings._twilio_byoc('+12025550144'), {'byoc': sid})
        self.api.reject = (409, 20409)
        self._review(rec, name='South').action_apply()
        self.assertEqual(rec.state, 'uncertain')

    def test_interconnect_records_mappings_and_deletion_order(self):
        trunk = self._apply(self._draft('trunk'))
        domains = [self._apply(self._draft('domain', hostname=host + '.sip.twilio.com', trunk_sid=trunk.sid))
                   for host in ('routea', 'routeb')]
        record = self._draft('ip', ip_network='192.0.2.40/30')
        with self.assertRaises(ValidationError):
            self._review(record)
        self._apply(record, interconnect=True)
        self._apply(record, name='Updated location', interconnect=True)
        mapping = self._apply(self._draft('mapping', ip_sid=record.sid, domain_sid=domains[0].sid),
                              interconnect=True)
        self._apply(mapping, domain_sid=domains[1].sid, interconnect=True)
        self.assertEqual(self.api.changes[-1][2], {'SipDomainSid': domains[1].sid})
        for item in (record, domains[1]):
            with self.assertRaises(ValidationError):
                self._review(item, 'retire', interconnect=True)
        self._apply(mapping, 'retire', interconnect=True)
        self._apply(record, 'retire', interconnect=True)
        for domain in domains:
            self._apply(domain, 'retire')
        self._apply(trunk, 'retire')
        self.assertFalse(any(table for _, table in self.api.tables.values()))

    def test_lookup_access_scoped_parents_and_pagination(self):
        _, _, trunk = self.api.seed_trunk()
        ip = self.api.seed('IpRecords', friendly_name='Gateway', ip_address='192.0.2.4', cidr_prefix_length=30)
        domain = self.api.seed('Domains', friendly_name='Site', byoc_trunk_sid=trunk, secure=True,
                               domain_name='carrier.sip.twilio.com', sip_registration=False)
        sid = self.api.seed('SourceIpMappings', ip_record_sid=ip, sip_domain_sid=domain)
        for kind in KINDS:
            rec = self._draft(kind)
            rec.action_list()
            self.assertIn(KINDS[kind][0], rec.directory)
        self.api.rows('IpRecords')[ip]['account_sid'] = key('AC')
        rec = self._draft('mapping', lookup=sid)
        with self.assertRaises(UserError):
            rec.action_refresh()
        self.assertFalse(rec.sid)
        self.api.reject_page = True
        with self.assertRaises(UserError):
            rec.action_list()
        self.assertFalse(rec.directory)
        self.assertFalse(self.api.changes)

    def test_unnamed_resources_can_be_listed_and_loaded(self):
        policy, target, trunk = self.api.seed_trunk()
        self.api.rows('Targets')[target]['friendly_name'] = None
        for kind, collection, sid in (('policy', 'ConnectionPolicies', policy), ('trunk', 'ByocTrunks', trunk)):
            self.api.rows(collection)[sid]['friendly_name'] = None
            rec = self._draft(kind)
            rec.action_list()
            self.assertIn(sid, rec.directory)
            rec.lookup = sid
            rec.action_refresh()
            self.assertEqual((rec.state, rec.name), ('linked', sid))
        self.assertFalse(self.api.changes)

    def test_long_target_label_from_twilio_can_be_loaded(self):
        policy, target, _ = self.api.seed_trunk()
        self.api.rows('Targets')[target]['friendly_name'] = 'Gateway ' * 12 + 'A'
        rec = self._draft('policy', lookup=policy)
        rec.action_refresh()
        self.assertEqual(rec.target_ids.name, 'Gateway ' * 12 + 'A')

    def test_external_target_uri_can_be_loaded_without_its_password(self):
        policy, target, trunk = self.api.seed_trunk()
        self.api.rows('Targets')[target]['target'] = 'sip:line:hidden@gateway.example.org;edge=dublin'
        rec = self._draft('policy', lookup=policy)
        rec.action_refresh()
        self.assertEqual(rec.target_ids.uri, 'sip:line@gateway.example.org;edge=dublin')
        activate(self.env, trunk)
        self.api.rows('Targets')[target]['target'] = 'https://gateway.example.org'
        with self.assertRaises(UserError):
            rec.action_refresh()

    def test_created_resource_with_a_lost_readback_stays_ours(self):
        rec = self._draft('policy')
        with patch('odoo.addons.connect_twilio.models.byoc.ByocPlan.verify', side_effect=UserError('Timeout')):
            self._review(rec).action_apply()
        self.assertEqual(rec.state, 'uncertain')
        self.assertTrue(rec.sid)
        rec.action_refresh()
        self.assertTrue(rec.created_here)
        self._apply(rec, 'retire')

    def test_changed_target_invalidates_outbound_review(self):
        _, target, sid = self.api.seed_trunk()
        rec = self._draft('trunk', lookup=sid)
        rec.action_refresh()
        review = self._review(rec, 'activate')
        self.api.rows('Targets')[target]['weight'] = 1
        with self.assertRaises(UserError):
            review.action_apply()
        self.assertFalse(self.settings.twilio_byoc_route_id)
        self.api.rows('Targets')[target]['enabled'] = False
        with self.assertRaises(ValidationError):
            self._review(rec, 'activate')

    def test_unconfirmed_creation_and_reset_on_account_switch(self):
        rec = self._draft('policy')
        self.api.timeout = True
        review = self._review(rec)
        review.action_apply()
        self.assertEqual(rec.state, 'uncertain')
        with self.assertRaises(UserError):
            review.action_apply()
        self.assertEqual(len(self.api.changes), 1)
        self.api.timeout = False
        _, _, trunk = self.api.seed_trunk()
        activate(self.env, trunk)
        self.settings.account_sid = key('AC')
        self.assertFalse(self.settings.twilio_byoc_route_id)
        self.assertFalse(self.settings.twilio_manage_byoc)
        with self.assertRaises(ValidationError):
            rec.action_list()
