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
                            'telnyx_verify_channels': 'sms', 'telnyx_verify_profile': cls.profile})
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
            # The shared ledger leaves answered_user empty until the call ends.
            'partner': cls.partner.id, 'telnyx_logged': True,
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
        self.spec = {'children': {'model': 'res.partner', 'link': 'parent_id',
                                  'label': 'Documents', 'sequence': 1}}
        self.startPatcher(patch.object(type(self.partner), '_connect_document_types', return_value=self.spec))
        self.provider = self.startPatcher(patch.object(type(self.settings), '_telnyx_api_request', side_effect=self.api))
        self.deliveries = []
        self.submissions = []
        self.wrong = False
        self.timeout = False
        self.receipt_type = False
        self.policy = {'id': self.profile, 'daily_spend_limit_enabled': True, 'daily_spend_limit': 2,
                       'sms': {'code_length': 6, 'whitelisted_destinations': ['US']}}

    def api(self, method, path, payload=None, **kw):
        if method == 'GET' and path == 'verify_profiles/' + self.profile:
            return {'data': self.policy}
        self.assertEqual(method, 'POST')
        if path in ('verifications/sms', 'verifications/call', 'verifications/whatsapp'):
            self.assertEqual(payload, {'phone_number': self.number, 'verify_profile_id': self.profile,
                                       'timeout_secs': 300})
            self.deliveries.append(path)
            if self.timeout:
                raise UserError('Unconfirmed')
            return {'data': dict(payload, id=self.verification, status='pending',
                                 type=self.receipt_type or path.split('/')[-1])}
        self.assertEqual(path, 'verifications/%s/actions/verify' % self.verification)
        self.assertEqual(set(payload), {'code'})
        self.submissions.append(path)
        return {'data': {'phone_number': '+12025550198' if self.wrong else self.number,
                         'response_code': 'accepted' if payload['code'] in ('019358', '00019358') else 'rejected'}}

    def begin(self, channel='sms'):
        info = self.operator.telnyx_begin_verification(*self.args, True, channel)
        self.assertEqual(set(info), {'page', 'seconds', 'reference'})
        self.assertEqual(info['page'], 'https://odoo.example.test/telnyx/verify')
        self.assertEqual(self.leg.telnyx_verify_data['stage'], 'queued')
        self.assertFalse(self.deliveries)
        token = self.leg.telnyx_verify_hash
        self.leg._send_verification(token)
        self.leg._send_verification(token)
        self.assertEqual(self.deliveries, ['verifications/' + channel])
        return info['reference']

    def test_allowed_channels_require_their_own_consent_and_policy(self):
        card = self.operator.telnyx_number_card(self.number)
        self.assertEqual(card['verifyChannels'], ['sms'])
        self.assertNotIn(self.profile, str(card))
        with self.assertRaises(AccessError):
            self.settings.with_user(self.agent.user).read(['telnyx_verify_channels'])
        for channel in ('call', 'whatsapp', 'flashcall', 'sms/send', False, ['sms']):
            with self.assertRaises(UserError):
                self.operator.telnyx_begin_verification(*self.args, True, channel)
        self.settings.telnyx_verify_channels = 'whatsapp_call'
        self.assertEqual(self.operator.telnyx_number_card(self.number)['verifyChannels'], ['whatsapp', 'call'])
        with self.assertRaises(UserError):
            self.operator.telnyx_begin_verification(*self.args, True)
        with self.assertRaises(UserError):
            self.operator.telnyx_begin_verification(*self.args, False, 'call')
        self.provider.assert_not_called()
        for policy in (None, {}, {'code_length': 5, 'whitelisted_destinations': ['US']},
                       {'code_length': 7, 'whitelisted_destinations': ['PL']}):
            self.policy['call'] = policy
            with self.assertRaises(UserError):
                self.operator.telnyx_begin_verification(*self.args, True, 'call')
        self.assertFalse(self.deliveries)
        self.assertFalse(self.leg.telnyx_verify_data)

    def test_whatsapp_has_its_own_code_length_and_one_use_grant(self):
        self.settings.telnyx_verify_channels = 'whatsapp'
        self.policy['whatsapp'] = {'code_length': 8, 'whitelisted_destinations': ['US']}
        ref = self.begin('whatsapp')
        self.assertFalse(self.channels._approve_verification(ref, '019358'))
        self.assertFalse(self.submissions)
        self.assertEqual(self.leg.telnyx_verify_data['channel'], 'whatsapp')
        self.assertTrue(self.channels._approve_verification(ref, '00019358'))
        self.assertEqual(self.operator.telnyx_open_verified(ref)['id'], self.document.id)
        with self.assertRaises(AccessError):
            self.operator.telnyx_open_verified(ref)

    def test_call_requires_private_entry_and_revocation_blocks_a_grant(self):
        self.settings.telnyx_verify_channels = 'sms_call'
        self.policy['call'] = self.policy['sms']
        ref = self.begin('call')
        self.assertTrue(self.channels._approve_verification(ref, '019358'))
        self.settings.telnyx_verify_channels = 'sms'
        with self.assertRaises(AccessError):
            self.operator.telnyx_open_verified(ref)

    def test_disabling_the_selected_channel_cancels_the_queued_request(self):
        self.settings.telnyx_verify_channels = 'sms_whatsapp'
        self.policy['whatsapp'] = self.policy['sms']
        self.operator.telnyx_begin_verification(*self.args, True, 'whatsapp')
        self.settings.telnyx_verify_channels = 'sms'
        self.leg._send_verification(self.leg.telnyx_verify_hash)
        self.assertFalse(self.deliveries)
        self.assertFalse(self.leg.telnyx_verify_hash)

    def test_wrong_delivery_type_has_no_sms_fallback_or_new_quota(self):
        self.settings.telnyx_verify_channels = 'sms_whatsapp_call'
        self.policy['call'] = self.policy['whatsapp'] = self.policy['sms']
        self.receipt_type = 'sms'
        ref = self.begin('call')
        self.assertFalse(self.leg.telnyx_verify_hash)
        self.assertFalse(self.channels._approve_verification(ref, '019358'))
        for channel in ('sms', 'whatsapp'):
            with self.assertRaisesRegex(UserError, 'limit'):
                self.operator.telnyx_begin_verification(*self.args, True, channel)
        self.assertEqual(self.deliveries, ['verifications/call'])

    def test_opt_out_covers_all_methods_before_and_after_enqueue(self):
        self.settings.telnyx_verify_channels = 'sms_whatsapp_call'
        self.policy['call'] = self.policy['whatsapp'] = self.policy['sms']
        self.operator.telnyx_begin_verification(*self.args, True, 'call')
        receive_subscription(self.env, recipient=self.number)
        self.leg._send_verification(self.leg.telnyx_verify_hash)
        for channel in ('sms', 'whatsapp', 'call'):
            with self.assertRaisesRegex(UserError, 'opted out'):
                self.operator.telnyx_begin_verification(*self.args, True, channel)
        self.assertFalse(self.deliveries)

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

    def test_only_the_connected_employee_can_verify(self):
        self.assertTrue(self.operator.telnyx_verification_selection(*self.args[:2]))
        self.call.answered_user = self.peer.user
        with self.assertRaises(AccessError):
            self.operator.telnyx_verification_selection(*self.args[:2])
        self.call.answered_user = False
        self.channels.create({
            'sid': 'v3:verify-second', 'call': self.call.id, 'parent_channel': self.parent.id,
            'called_user': self.peer.user.id, 'called_pbx_user': self.peer.id, 'status': 'in-progress'})
        with self.assertRaises(AccessError):
            self.operator.telnyx_verification_selection(*self.args[:2])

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
        self.assertEqual(len(self.deliveries), 1)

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
        self.assertEqual(len(self.deliveries), 1)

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
        self.assertEqual(len(self.deliveries), 1)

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
        self.env['ir.access'].create({'operation': 'crud','name': 'Withdraw access to the chosen document',
                                    'model_id': self.env['ir.model']._get_id('res.partner'),
                                    'domain': str([('id', '!=', self.document.id)])})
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
        self.assertEqual(len(self.deliveries), 1)

    def test_wrong_recipient_in_success_response(self):
        ref = self.begin()
        self.wrong = True
        self.assertFalse(self.channels._approve_verification(ref, '019358'))
        with self.assertRaises(AccessError):
            self.operator.telnyx_open_verified(ref)

    def test_conflicting_verification_receipts(self):
        for nested in (True, False):
            delivery = dict(phone_number=self.number, verify_profile_id=self.profile,
                            type='sms', status='pending', id=self.verification)
            for value, check in [(self.policy, checked_profile), (delivery, checked_delivery)]:
                response = {'data': dict(value)}
                (response['data'] if nested else response)['errors'] = ['refused']
                if check == checked_profile:
                    with self.assertRaises(UserError):
                        check(response, self.profile, self.number)
                else:
                    self.assertFalse(check(response, self.profile, self.number))
        ref = self.begin()
        self.provider.side_effect = None
        self.provider.return_value = {'errors': ['refused'], 'data': {
            'phone_number': self.number, 'response_code': 'accepted'}}
        self.assertFalse(self.channels._approve_verification(ref, '019358'))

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
        ambiguous = self.url_open('/telnyx/verify', data=dict(body, confirmed=['yes', 'no']))
        self.assertIn('could not confirm', ambiguous.text)
        self.assertFalse(self.submissions)
        success = self.url_open('/telnyx/verify', data=dict(body, confirmed='yes'))
        self.assertIn('Phone confirmed', success.text)
        for value in (self.partner.name, self.document.name, self.number, self.verification, '019358', ref):
            self.assertNotIn(value, success.text)
        self.env.invalidate_all()
        self.assertEqual(self.operator.telnyx_open_verified(ref)['id'], self.document.id)
