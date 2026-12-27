"""Channel lifecycle, estimates and typing through the installed Twilio SDK."""

from datetime import timedelta
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged

from ..models.twilio_api import TwilioTransport
from .common import TwilioTestCommon, fixture_number, response
from .test_catalog import ACCOUNT, OTHER, CatalogHTTP

BASE = '/v2/Channels/Senders'
WABA = '18005555555'
PHONE = fixture_number(74)
CUSTOMER = fixture_number(75)


class SenderHTTP(CatalogHTTP):

    def __init__(self):
        super().__init__()
        self.sender['configuration'] = {'waba_id': WABA, 'user_access_token': 'do-not-copy'}
        self.additional = None
        self.sid = 'XE' + uuid4().hex
        self.services = []
        self.fail_name = False
        self.typing = True
        self.estimate = {
            'country': 'BR', 'lookbackWindow': 'L7D', 'currency': 'BRL',
            'estimates': [{'bidAmount': 2500, 'targetedUsers': 1000,
                           'estimatedDeliveries': {'lower': 420, 'upper': 650},
                           'estimatedCost': {'lower': 10.5, 'upper': 16.25}}],
        }

    def __call__(self, method, url, **kwargs):
        path = urlsplit(url).path
        data = kwargs.get('data') or {}
        self.calls.append((method, path, data, kwargs.get('params') or {}))
        if path == BASE and method == 'GET':
            senders = [self.sender] + ([self.additional] if self.additional else [])
            return response({'senders': senders, 'meta': {'key': 'senders', 'next_page_url': None}})
        if path == BASE and method == 'POST':
            self.additional = dict(data, sid=self.sid, status='PENDING_VERIFICATION')
            return response(self.additional, 202)
        if path == BASE + '/' + self.sid:
            if method == 'DELETE':
                self.additional = None
                return response(status=204)
            if method == 'POST' and 'configuration' in data:
                if self.failure:
                    return response({'code': 20400, 'message': data['configuration']['verification_code']}, 400)
                self.additional['status'] = 'VERIFYING'
                return response(dict(self.additional, configuration=data['configuration']), 202)
            if method == 'POST':
                profile = dict(data['profile'])
                if 'name' in profile:
                    self.additional.update(pending_display_name=profile.pop('name'),
                                           pending_display_name_status='PENDING_REVIEW')
                self.additional['profile'].update(profile)
                return response(dict(self.additional, display_name_status='error' if self.fail_name else 'updating',
                                     pending_display_name_status=None), 202)
            return response(self.additional)
        if path == '/v1/Services':
            return response({'services': self.services, 'meta': {'key': 'services', 'next_page_url': None}})
        if path == '/v3/MessageCostEstimate':
            return response(self.estimate)
        if path in ('/v2/Indicators/Typing.json', '/v3/Indicators/Typing.json'):
            return response({'success': self.typing}, 200)
        raise AssertionError((method, path))


@tagged('at_install', '-post_install')
class TestSenderAdmin(TwilioTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].search([], limit=1)
        cls.settings.write({'account_sid': ACCOUNT, 'auth_token': 'local_auth', 'twilio_region': 'us1',
                            'twilio_allow_wa_removal': False, 'twilio_manage_wa_senders': False,
                            'twilio_wa_typing': 'off', 'twilio_verify_requests': True, 'twilio_signature_mode': 'token'})
        cls.senders = cls.env['connect.whatsapp_sender']
        cls.operator = new_test_user(cls.env, login='waoperator',
                                     groups='base.group_user,base.group_partner_manager,connect.group_user')
        cls.env['connect.user'].with_context(no_twilio_create=True).create({
            'user': cls.operator.id, 'message_provider': 'twilio', 'sip_enabled': False, 'client_enabled': False})
        cls.messages = cls.env['connect.message']

    def setUp(self):
        super().setUp()
        self.api = SenderHTTP()
        self.startPatcher(patch.object(TwilioTransport, 'request', side_effect=self.api))
        self.sender = self.senders.create({'number': PHONE, 'wa_waba_id': WABA, 'wa_new_name': 'Customer care'})

    def apply(self):
        return self.sender.with_context(twilio_review_revision=self.sender.wa_review_revision).action_twilio_apply_sender()

    def register(self):
        self.settings.twilio_manage_wa_senders = True
        self.sender.action_twilio_review_sender()
        self.apply()

    def online(self):
        self.register()
        self.api.additional['status'] = 'ONLINE'
        self.sender.action_twilio_read_sender()

    def inbound(self, *, signed=True, recovered=False):
        sid = 'SM' + uuid4().hex
        self.messages._receive_twilio({
            'AccountSid': ACCOUNT, 'MessageSid': sid, 'MessageStatus': 'received',
            'From': 'whatsapp:' + CUSTOMER, 'To': 'whatsapp:' + PHONE, 'Body': 'Hello'},
            verified=signed, recovered_at=fields.Datetime.now() if recovered else None)
        return self.messages.search([('message_sid', '=', sid)]).with_user(self.operator)

    def test_registration_requires_existing_waba_and_explicit_review(self):
        with self.assertRaises(UserError):
            self.sender.action_twilio_review_sender()
        self.settings.twilio_manage_wa_senders = True
        with self.assertRaises(AccessError):
            self.sender.with_user(self.operator).action_twilio_review_sender()
        with self.assertRaises(AccessError):
            self.sender.wa_owned_sid = self.api.sid
        self.assertFalse(self.api.calls)
        self.sender.wa_waba_id = '12345'
        with self.assertRaises(ValidationError):
            self.sender.action_twilio_review_sender()
        self.sender.wa_waba_id = WABA
        with patch.dict(self.api.sender, sender_id='whatsapp:' + PHONE), self.assertRaises(UserError):
            self.sender.action_twilio_review_sender()
        self.sender.action_twilio_review_sender()
        with self.assertRaises(UserError):
            self.sender.action_twilio_apply_sender()
        self.sender.wa_verification_method = 'voice'
        with self.assertRaises(UserError):
            self.apply()
        self.assertFalse(self.api.changes)
        self.register()
        self.assertEqual(self.api.changes, [('POST', BASE, {
            'sender_id': 'whatsapp:' + PHONE, 'configuration': {'waba_id': WABA, 'verification_method': 'voice'},
            'profile': {'name': 'Customer care'}})])
        self.assertEqual(self.sender.sid, self.api.sid)
        self.assertEqual(self.sender.twilio_account_sid, ACCOUNT)
        self.assertEqual(self.sender.wa_owned_sid, self.api.sid)
        self.assertEqual(self.sender.status, 'PENDING_VERIFICATION')
        self.assertNotIn('do-not-copy', self.sender.wa_review_preview)
        with self.assertRaises(UserError):
            self.apply()
        with self.assertRaises(ValidationError):
            self.sender.number = CUSTOMER

    def test_verification_code_is_not_persisted_or_echoed_on_error(self):
        self.register()
        self.assertTrue(self.sender.wa_can_verify)
        with self.assertRaises(AccessError):
            self.sender.with_user(self.operator).action_twilio_verify_sender('000000')
        with self.assertRaises(ValidationError):
            self.sender.action_twilio_verify_sender('1234')
        code = '435790'
        self.api.failure = True
        with self.assertRaises(UserError) as error:
            self.sender.action_twilio_verify_sender(code)
        self.assertNotIn(code, str(error.exception))
        self.api.failure = False
        self.sender.action_twilio_verify_sender(code)
        self.assertEqual(self.api.changes[-1][-1], {'configuration': {'verification_code': code}})
        self.assertEqual(self.sender.status, 'VERIFYING')
        self.assertFalse(self.sender.wa_can_verify)
        for field in ('offline_reasons', 'wa_review_preview', 'wa_pending_name', 'wa_name_status', 'profile_name'):
            self.assertNotIn(code, self.sender[field] or '')
        with self.assertRaises(ValidationError):
            self.sender.action_twilio_verify_sender(code)
        self.assertEqual(len(self.api.changes), 3)

    def test_profile_changes_leave_routes_and_active_name_untouched(self):
        self.online()
        self.sender.write({'wa_new_name': 'Support', 'wa_new_about': 'By appointment',
                           'wa_new_emails': 'care@example.org', 'wa_new_websites': 'https://shop.example.org/'})
        self.sender.action_twilio_review_sender()
        self.api.additional['webhook'] = {'callback_url': 'https://moved.example.org/?token=private'}
        with self.assertRaises(UserError):
            self.apply()
        self.sender.action_twilio_review_sender()
        self.assertNotIn('private', self.sender.wa_review_preview)
        self.apply()
        self.assertEqual(self.api.changes[-1][-1], {'profile': {
            'name': 'Support', 'about': 'By appointment',
            'emails': [{'email': 'care@example.org', 'label': 'Email'}],
            'websites': [{'website': 'https://shop.example.org/', 'label': 'Website'}]}})
        self.assertEqual(self.sender.profile_name, 'Customer care')
        self.assertEqual(self.sender.wa_pending_name, 'Support')
        self.sender.action_twilio_read_sender()
        self.assertEqual(self.sender.wa_name_status, 'PENDING_REVIEW')
        self.api.fail_name = True
        self.sender.wa_new_name = 'Again'
        self.sender.action_twilio_review_sender()
        self.apply()
        self.assertIn('not confirmed', self.sender.wa_review_preview)
        self.sender.wa_new_logo_url = 'file:///private'
        with self.assertRaises(ValidationError):
            self.sender.action_twilio_review_sender()

    def test_sender_stays_usable_while_twilio_applies_a_profile_change(self):
        self.online()
        self.api.additional['status'] = 'ONLINE:UPDATING'
        self.sender.wa_new_about = 'By appointment'
        self.sender.action_twilio_review_sender()
        self.apply()
        self.assertEqual(self.sender.status, 'ONLINE')
        self.api.additional['status'] = 'OFFLINE'
        self.sender.action_twilio_read_sender()
        self.assertEqual(self.sender.status, 'OFFLINE')

    def test_ownership_and_sender_identity_are_rechecked(self):
        self.online()
        self.api.additional['sender_id'] = 'whatsapp:' + CUSTOMER
        with self.assertRaises(UserError):
            self.sender.action_twilio_read_sender()
        self.settings.account_sid = OTHER
        with self.assertRaises(ValidationError):
            self.sender.action_twilio_read_sender()
        self.settings.write({'account_sid': ACCOUNT, 'auth_token': False, 'twilio_api_key': 'SK' + '1' * 32,
                             'twilio_api_secret': 'local_secret'})
        with self.assertRaises(ValidationError):
            self.sender.action_twilio_read_sender()
        self.assertEqual(len(self.api.changes), 1)

    def test_removal_requires_ownership_no_assignments_and_no_pending_messages(self):
        self.online()
        self.sender.write({'wa_remove': True, 'wa_confirm_sid': self.api.sid})
        with self.assertRaises(ValidationError):
            self.sender.action_twilio_review_sender()
        self.settings.twilio_allow_wa_removal = True
        self.api.services = [{'account_sid': ACCOUNT, 'sid': 'MG' + uuid4().hex}]
        with self.assertRaises(UserError):
            self.sender.action_twilio_review_sender()
        self.api.services = []
        user = self.env['connect.user'].search([('user', '=', self.operator.id)])
        user.whatsapp_sender_id = self.sender
        with self.assertRaises(UserError):
            self.sender.action_twilio_review_sender()
        user.whatsapp_sender_id = False
        message = self.messages.create({'account_sid': ACCOUNT, 'message_sid': 'SM' + uuid4().hex,
                                        'message_type': 'WhatsApp', 'from_number': PHONE, 'to_number': CUSTOMER,
                                        'sender_user': self.operator.id, 'status': 'scheduled'})
        with self.assertRaises(UserError):
            self.sender.action_twilio_review_sender()
        message.status = 'canceled'
        self.sender.action_twilio_review_sender()
        self.apply()
        self.assertEqual(self.api.changes[-1][:2], ('DELETE', BASE + '/' + self.api.sid))
        self.assertTrue(self.sender.no_sync)
        self.assertFalse(self.sender.sid or self.sender.wa_owned_sid)
        self.assertEqual(self.sender.status, 'REMOVED')
        self.assertTrue(message.exists())

    def test_registered_number_does_not_inherit_grants_windows_or_replies(self):
        self.online()
        grants = self.env['connect.twilio.whatsapp.permission']

        def accept():
            sid = 'SM' + uuid4().hex
            self.messages._receive_twilio({
                'AccountSid': ACCOUNT, 'MessageSid': sid, 'MessageStatus': 'received',
                'From': 'whatsapp:' + CUSTOMER, 'To': 'whatsapp:' + PHONE, 'Body': 'VOICE_CALL_REQUEST',
                'ButtonPayload': 'ACCEPTED', 'CallPermissionIsPermanent': 'true'}, verified=True)
            return self.messages.search([('message_sid', '=', sid)])

        old = accept()
        self.assertEqual(old.twilio_wa_registration, self.api.sid)
        self.assertEqual(grants._state(ACCOUNT, PHONE, CUSTOMER), 'accepted')
        self.assertTrue(old.action_twilio_reply())
        self.settings.twilio_allow_wa_removal = True
        self.sender.write({'wa_remove': True, 'wa_confirm_sid': self.api.sid})
        self.sender.action_twilio_review_sender()
        self.apply()
        self.assertTrue(accept().twilio_unmatched)
        self.assertEqual(grants._state(ACCOUNT, PHONE, CUSTOMER), 'unknown')
        self.api.sid = 'XE' + uuid4().hex
        self.sender.write({'no_sync': False, 'wa_new_name': 'New registration'})
        self.online()
        with self.assertRaises(ValidationError):
            grants._require_grant(PHONE, CUSTOMER)
        with self.assertRaises(ValidationError):
            old.action_twilio_reply()
        with self.assertRaisesRegex(ValidationError, '24-hour'):
            self.sender.send_whatsapp(CUSTOMER, 'New conversation')
        failed = self.messages.create({
            'account_sid': ACCOUNT, 'message_sid': 'SM' + uuid4().hex,
            'direction': 'outgoing', 'status': 'failed', 'from_number': PHONE, 'to_number': CUSTOMER,
            'message_type': 'WhatsApp', 'twilio_wa_registration': old.twilio_wa_registration})
        with patch.object(type(self.settings), '_get_message_provider', return_value='twilio'):
            with self.assertRaisesRegex(ValidationError, 'registration changed'):
                failed.action_retry()
        self.assertTrue(accept().action_twilio_reply())
        self.assertEqual(grants._state(ACCOUNT, PHONE, CUSTOMER), 'accepted')
        self.assertNotEqual(old.twilio_wa_registration, self.api.sid)

    def test_import_never_confers_remote_removal(self):
        self.settings.write({'twilio_manage_wa_senders': True, 'twilio_allow_wa_removal': True})
        self.api.additional = dict(self.api.sender, sid=self.api.sid, sender_id='whatsapp:' + PHONE)
        self.sender.write({'sid': self.api.sid, 'twilio_account_sid': ACCOUNT,
                           'wa_remove': True, 'wa_confirm_sid': self.api.sid})
        with self.assertRaises(ValidationError):
            self.sender.action_twilio_review_sender()
        self.assertFalse(self.api.changes)

    def test_estimates_validate_country_currency_and_range_without_bidding(self):
        self.settings.write({'twilio_estimate_country': self.env.ref('base.br').id, 'twilio_estimate_window': 'L7D'})
        with self.assertRaises(AccessError):
            self.settings.with_user(self.operator).action_twilio_estimate_whatsapp()
        self.settings.action_twilio_estimate_whatsapp()
        self.assertEqual(self.api.calls[-1][3], {'country': 'BR', 'lookbackWindow': 'L7D'})
        for value in ('BRL', '420–650', '2500', '10.5–16.25'):
            self.assertIn(value, self.settings.twilio_estimate)
        self.settings.twilio_estimate_window = 'L1D'
        self.assertFalse(self.settings.twilio_estimate)
        with self.assertRaises(UserError):
            self.settings.action_twilio_estimate_whatsapp()
        self.api.estimate.update(lookbackWindow='L1D', estimates=[{'bidAmount': 100, 'targetedUsers': 1000,
                                                               'estimatedCost': {'lower': 9, 'upper': 1}}])
        with self.assertRaises(UserError):
            self.settings.action_twilio_estimate_whatsapp()
        self.assertFalse(self.api.changes)

    def test_an_operator_without_document_write_access_cannot_mark_a_message_read(self):
        self.online()
        self.settings.twilio_wa_typing = 'v3'
        viewer = new_test_user(self.env, login='waviewer', groups='base.group_user,connect.group_user')
        self.env['connect.user'].with_context(no_twilio_create=True).create({
            'user': viewer.id, 'message_provider': 'twilio', 'sip_enabled': False, 'client_enabled': False})
        message = self.inbound().with_user(viewer)
        self.assertEqual(message.res_model, 'res.partner')
        self.assertFalse(message.twilio_can_type)
        with self.assertRaises(AccessError):
            message.action_twilio_typing()
        self.assertEqual(len(self.api.changes), 1)

    def test_explicit_v2_and_v3_typing_is_throttled_and_does_not_send_a_message(self):
        self.online()
        message = self.inbound()
        self.assertFalse(message.twilio_can_type)
        with self.assertRaises(ValidationError):
            message.action_twilio_typing()
        self.settings.twilio_wa_typing = 'v3'
        self.assertEqual(len(self.api.changes), 1)
        message.action_twilio_typing()
        self.assertEqual(self.api.changes[-1], ('POST', '/v3/Indicators/Typing.json',
                                                {'channel': 'WHATSAPP', 'messageId': message.message_sid}))
        with self.assertRaises(UserError):
            message.action_twilio_typing()
        self.settings.twilio_wa_typing = 'v2'
        second = self.inbound()
        self.assertTrue(second.twilio_can_type)
        second.action_twilio_typing()
        self.assertEqual(self.api.changes[-1], ('POST', '/v2/Indicators/Typing.json',
                                                {'channel': 'whatsapp', 'messageId': second.message_sid}))
        self.assertEqual(second.status, 'received')
        self.assertEqual(len(self.api.changes), 3)

    def test_no_typing_for_recovery_unsigned_expired_or_unmatched_and_no_automatic_fallback(self):
        self.online()
        self.settings.twilio_wa_typing = 'v3'
        for message in (self.inbound(signed=False), self.inbound(recovered=True), self.inbound()):
            if message.twilio_verified_arrival:
                message.sudo().twilio_received_at -= timedelta(hours=25)
            with self.assertRaises(ValidationError):
                message.action_twilio_typing()
        msg = self.inbound()
        msg.sudo().twilio_unmatched = True
        with self.assertRaises(AccessError):
            msg.action_twilio_typing()
        with self.assertRaises(ValidationError):
            msg.sudo().action_twilio_typing()
        msg.sudo().twilio_unmatched = False
        self.api.typing = False
        with self.assertRaises(UserError):
            msg.action_twilio_typing()
        self.assertEqual(len(self.api.changes), 2)
        self.assertFalse(msg.twilio_typing_at)
