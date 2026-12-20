from datetime import timedelta
from unittest.mock import patch

from lxml import html

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import HttpCase, tagged

from ..models.document_verification import checked_delivery, checked_profile
from .common import TelnyxTestCommon, receive_subscription


@tagged('post_install', '-at_install')
class TestTelnyxDocumentVerification(TelnyxTestCommon, HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo().search([], limit=1)
        cls.profile = '4945ff81-d9f1-44ed-a20d-ecaf7e743a3a'
        cls.verification = 'b7c1f1c0-7a9d-4f0a-9d3e-2f6a1c4b8e21'
        cls.settings.write({'telnyx_verify_requests': True, 'telnyx_verify_documents': True,
                            'telnyx_messaging_profile_id': 'sms-default',
                            'telnyx_verify_profile': cls.profile})
        cls.agent = cls._create_web_phone_user('sms-document-agent')
        cls.peer = cls._create_web_phone_user('sms-document-peer')
        for person in (cls.agent, cls.peer):
            cls._grant_group(person.user, 'connect.group_user')
        cls.number = '+12025550182'
        cls.partner = cls.env['res.partner'].create({
            'name': 'Phone verification customer', 'phone': cls.number, 'country_id': cls.env.ref('base.us').id})
        cls.document = cls.env['res.partner'].create({
            'name': 'Sensitive document', 'parent_id': cls.partner.id, 'type': 'other'})
        cls.another = cls.env['res.partner'].create({'name': 'Other record'})
        cls.call = cls.env['connect.call'].create({
            'caller': cls.number, 'called': '+12025550123', 'direction': 'incoming', 'status': 'in-progress',
            'partner': cls.partner.id, 'answered_user': cls.agent.user.id, 'telnyx_logged': True,
            'routing_company_id': cls.env.company.id, 'called_users': [(4, cls.agent.user.id)]})
        cls.channels = cls.env['connect.channel'].sudo()
        cls.parent = cls.channels.create({
            'sid': 'v3:verify-customer', 'call': cls.call.id, 'technical_direction': 'inbound',
            'caller': cls.number, 'called': cls.call.called, 'status': 'in-progress'})
        cls.leg = cls.channels.create({
            'sid': 'v3:verify-employee', 'call': cls.call.id, 'technical_direction': 'inbound',
            'parent_channel': cls.parent.id, 'called_user': cls.agent.user.id, 'telnyx_capture_verified': True,
            'called_pbx_user': cls.agent.id, 'caller': cls.number, 'status': 'in-progress',
            'called': cls.agent._telnyx_credential_uri(cls.agent.telnyx_client_username)})
        cls.operator = cls.env['connect.user'].with_user(cls.agent.user)
        cls.other = cls.env['connect.user'].with_user(cls.peer.user)
        cls.args = [cls.partner.id, 'children', cls.document.id]

    def setUp(self):
        super().setUp()
        self.spec = {'children': {'bridge': 'connect', 'model': 'res.partner', 'link': 'parent_id',
                                  'label': 'Documents', 'sequence': 1}}
        self.startPatcher(patch.object(type(self.partner), '_connect_document_types', return_value=self.spec))
        self.startPatcher(patch.object(type(self.env['oduist.license']), 'check_license', return_value=True))
        self.provider = self.startPatcher(patch.object(type(self.settings), '_telnyx_api_request', side_effect=self.api))
        self.sms = []
        self.submissions = []
        self.wrong = False
        self.timeout = False
        self.policy = {'id': self.profile, 'daily_spend_limit_enabled': True, 'daily_spend_limit': 2,
                       'sms': {'code_length': 6, 'whitelisted_destinations': ['US']}}

    def api(self, method, path, payload=None, **kw):
        if method == 'GET' and path == 'verify_profiles/' + self.profile:
            return {'data': self.policy}
        self.assertEqual(method, 'POST')
        if path == 'verifications/sms':
            self.assertEqual(payload, {'phone_number': self.number, 'verify_profile_id': self.profile,
                                       'timeout_secs': 300})
            self.sms.append(path)
            if self.timeout:
                raise UserError('Unconfirmed')
            return {'data': dict(payload, id=self.verification, status='pending', type='sms')}
        self.assertEqual(path, 'verifications/%s/actions/verify' % self.verification)
        self.assertEqual(set(payload), {'code'})
        self.submissions.append(path)
        return {'data': {'phone_number': '+12025550198' if self.wrong else self.number,
                         'response_code': 'accepted' if payload['code'] == '019358' else 'rejected'}}

    def begin(self):
        info = self.operator.telnyx_begin_verification(*self.args, True)
        self.assertEqual(set(info), {'page', 'seconds', 'reference'})
        self.assertEqual(info['page'], 'https://odoo.example.test/telnyx/verify')
        self.assertEqual(self.leg.telnyx_verify_data['stage'], 'queued')
        self.assertFalse(self.sms)
        token = self.leg.telnyx_verify_hash
        self.leg._send_verification(token)
        self.leg._send_verification(token)
        self.assertEqual(len(self.sms), 1)
        return info['reference']

    def test_single_document_code_cannot_authorize_another_employee(self):
        self.assertTrue(self.operator.telnyx_number_card(self.number)['verifyDocuments'])
        with self.assertRaises(AccessError):
            self.operator.telnyx_contact_action(self.partner.id, 'children')
        self.assertEqual(self.operator.telnyx_verification_selection(*self.args[:2])['model'], 'res.partner')
        ref = self.begin()
        self.assertEqual(self.operator.telnyx_open_verified(ref), {'waiting': True})
        with self.assertRaises(AccessError):
            self.other.telnyx_open_verified(ref)
        self.assertFalse(self.channels._approve_verification('unrelated', '019358'))
        self.assertTrue(self.channels._approve_verification(ref.lower(), '019358'))
        self.assertNotIn('019358', str(self.leg.telnyx_verify_data))
        self.assertNotIn(ref, str(self.leg.telnyx_verify_data))
        self.assertFalse(self.channels._approve_verification(ref, '019358'))
        self.assertEqual(len(self.submissions), 1)
        with self.assertRaises(AccessError):
            self.other.telnyx_open_verified(ref)
        self.assertEqual(self.operator.telnyx_open_verified(ref), {'id': self.document.id, 'model': 'res.partner'})
        self.assertFalse(self.leg.telnyx_verify_hash or self.leg.telnyx_verify_data)
        with self.assertRaises(AccessError):
            self.operator.telnyx_open_verified(ref)

    def test_refuse_wrong_document_unsigned_leg_or_missing_consent(self):
        with self.assertRaises(UserError):
            self.operator.telnyx_begin_verification(*self.args)
        with self.assertRaises(AccessError):
            self.operator.telnyx_begin_verification(self.partner.id, 'children', self.another.id, True)
        with self.assertRaises(AccessError):
            self.other.telnyx_begin_verification(*self.args, True)
        with self.assertRaises(AccessError):
            self.leg.with_user(self.agent.user).read(['telnyx_verify_data'])
        with self.assertRaises(AccessError):
            self.leg.with_context(document_verification=True).write({'telnyx_verify_data': {'stage': 'accepted'}})
        self.leg.telnyx_capture_verified = False
        with self.assertRaises(AccessError):
            self.operator.telnyx_begin_verification(*self.args, True)
        self.provider.assert_not_called()

    def test_phone_match_and_opt_out(self):
        self.another.mobile = self.number
        with self.assertRaises(AccessError):
            self.operator.telnyx_begin_verification(*self.args, True)
        self.another.mobile = False
        self.another.phone = self.number
        with self.assertRaises(AccessError):
            self.operator.telnyx_begin_verification(*self.args, True)
        self.another.phone = False
        receive_subscription(self.env, recipient=self.number)
        consent = self.env['connect.telnyx.sms.consent'].sudo()
        self.assertTrue(consent._latest(self.number, 'sms-default').blocked)
        with self.assertRaisesRegex(UserError, 'opted out'):
            self.operator.telnyx_begin_verification(*self.args, True)
        self.provider.assert_not_called()
        receive_subscription(self.env, recipient=self.number, sid='sms-rejoin', keyword='START',
                             time='2026-03-04T10:22:02.455Z')
        self.assertFalse(consent._latest(self.number, 'sms-default').blocked)
        self.assertTrue(self.begin())
        self.assertEqual(len(self.sms), 1)

    def test_refuse_second_reservation_on_another_leg_for_the_same_phone(self):
        ref = self.begin()
        self.operator.telnyx_cancel_verification(ref)
        peer = self.channels.create({
            'sid': 'v3:verify-peer-leg', 'technical_direction': 'inbound',
            'called_user': self.peer.user.id, 'called_pbx_user': self.peer.id,
            'caller': self.number, 'called': self.call.called,
            'parent_channel': self.parent.id, 'call': self.call.id, 'status': 'in-progress'})
        with self.assertRaisesRegex(UserError, 'limit'):
            peer._reserve_verification('unreachable', self.number, {})
        self.assertFalse(peer.telnyx_verify_hash)
        self.assertEqual(len(self.sms), 1)

    def test_three_bad_codes_and_no_immediate_resend(self):
        ref = self.begin()
        with self.assertRaises(UserError):
            self.operator.telnyx_begin_verification(*self.args, True)
        for value in ('۱۲۳۴۵۶', '19', '0' * 40, '123456', '123456', '123456', '019358'):
            self.assertFalse(self.channels._approve_verification(ref, value))
        self.assertEqual(len(self.submissions), 3)
        self.assertFalse(self.leg.telnyx_verify_data)
        with self.assertRaisesRegex(UserError, 'limit'):
            self.operator.telnyx_begin_verification(*self.args, True)
        self.assertEqual(len(self.sms), 1)

    def test_transfer_document_or_end_call_invalidates_approval(self):
        ref = self.begin()
        self.assertTrue(self.channels._approve_verification(ref, '019358'))
        self.document.parent_id = self.another
        with self.assertRaises(AccessError):
            self.operator.telnyx_open_verified(ref)
        self.document.parent_id = self.partner
        self.leg.status = 'completed'
        with self.assertRaises(AccessError):
            self.operator.telnyx_open_verified(ref)
        self.assertFalse(self.leg.telnyx_verify_hash or self.leg.telnyx_verify_data)

    def test_revoked_access_and_expiry(self):
        ref = self.begin()
        self.assertTrue(self.channels._approve_verification(ref, '019358'))
        self.env['ir.rule'].create({'name': 'Withdraw access to the chosen document',
                                    'model_id': self.env['ir.model']._get_id('res.partner'),
                                    'domain_force': str([('id', '!=', self.document.id)])})
        with self.assertRaises(AccessError):
            self.operator.telnyx_open_verified(ref)
        with patch.object(fields.Datetime, 'now', return_value=fields.Datetime.now() + timedelta(seconds=62)):
            self.assertFalse(self.channels._find_verification(ref))
            self.channels._expire_document_checks()
            self.assertFalse(self.leg.telnyx_verify_hash)

    def test_timeout_and_wrong_number_cannot_grant_access(self):
        self.timeout = True
        ref = self.begin()
        self.assertFalse(self.channels._approve_verification(ref, '019358'))
        self.assertFalse(self.submissions)
        self.assertFalse(checked_delivery({'data': {'phone_number': self.number, 'verify_profile_id': self.profile,
                        'type': 'sms', 'status': 'pending', 'id': self.verification, 'custom_code': 'example'}},
                                          self.profile, self.number))
        self.assertEqual(len(self.sms), 1)

    def test_wrong_recipient_in_success_response(self):
        ref = self.begin()
        self.wrong = True
        self.assertFalse(self.channels._approve_verification(ref, '019358'))
        with self.assertRaises(AccessError):
            self.operator.telnyx_open_verified(ref)

    def test_require_protective_profile(self):
        for opts in ({'daily_spend_limit_enabled': False}, {'daily_spend_limit': 0},
                     {'sms': {'code_length': 5, 'whitelisted_destinations': ['*']}},
                     {'sms': {'code_length': 6, 'whitelisted_destinations': ['PL']}}):
            with self.assertRaises(UserError):
                checked_profile({'data': dict(self.policy, **opts)}, self.profile, self.number)
        self.settings.telnyx_verify_profile = False
        with self.assertRaises(UserError):
            self.operator.telnyx_begin_verification(*self.args, True)
        with self.assertRaises(AccessError):
            self.operator.telnyx_contact_action(self.partner.id, 'children')
        self.settings.telnyx_verify_documents = False
        self.assertEqual(self.operator.telnyx_contact_action(self.partner.id, 'children')['id'], self.document.id)
        self.provider.assert_not_called()

    def test_private_form_posts_with_csrf_and_never_renders_doc_or_code(self):
        ref = self.begin()
        page = self.url_open('/telnyx/verify')
        self.assertEqual(page.status_code, 200)
        self.assertIn('no-store', page.headers['Cache-Control'])
        self.assertIn("frame-ancestors 'none'", page.headers['Content-Security-Policy'])
        csrf = html.fromstring(page.content).xpath('//input[@name="csrf_token"]/@value')[0]
        body = {'reference': ref, 'code': '019358', 'csrf_token': csrf}
        refused = self.url_open('/telnyx/verify', data=body)
        self.assertIn('could not confirm', refused.text)
        self.assertFalse(self.submissions)
        success = self.url_open('/telnyx/verify', data=dict(body, confirmed='yes'))
        self.assertIn('Phone confirmed', success.text)
        for value in (self.partner.name, self.document.name, self.number, self.verification, '019358', ref):
            self.assertNotIn(value, success.text)
        self.env.invalidate_all()
        self.assertEqual(self.operator.telnyx_open_verified(ref)['id'], self.document.id)
