from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from .common import fixture_number
from .service_http import ACCOUNT, AI, OTHER, PHONE, PN, SERVICE, WA, ServiceSendHTTP
from .test_messaging_service import ServiceCommon


@tagged('at_install', '-post_install')
class TestServiceDelivery(ServiceCommon):
    http = ServiceSendHTTP

    def setUp(self):
        super().setUp()
        self.startPatcher(patch.object(type(self.settings), '_get_message_provider', return_value='twilio'))
        self.link(pool=True)
        self.settings.write({'twilio_sms_service_id': self.service.id, 'twilio_sms_policy': 'pool'})
        self.customer = fixture_number(63)
        self.messages = self.env['connect.message'].with_user(self.operator)
        self.events = self.env['connect.twilio.message.event'].sudo()

    def send(self, **opts):
        return self.messages.send(self.customer, 'Your order is ready.', **opts)

    def receipt(self, sid, **extra):
        data = dict(AccountSid=ACCOUNT, MessageSid=sid, MessageStatus='delivered',
                    MessagingServiceSid=SERVICE, From=PHONE, To=self.customer)
        return self.events._ingest(dict(data, **extra), verified=True)

    def test_select_from_pool_without_exposing_membership(self):
        msg = self.send()
        body = self.api.changes[0][2]
        self.assertNotIn('From', body)
        self.assertEqual(body['MessagingServiceSid'], SERVICE)
        self.assertEqual(msg.twilio_service_name, 'Customer care')
        self.assertEqual(msg.status, 'accepted')
        self.assertFalse(msg.twilio_actual_sender)
        self.assertFalse(self.settings.with_user(self.operator).get_param('twilio_sms_service_id'))
        self.assertNotIn('twilio_sms_service_id', self.settings.with_user(self.operator).fields_get())
        self.receipt(msg.message_sid)
        self.assertEqual((msg.from_number, msg.twilio_actual_sender, msg.status), (PHONE, PHONE, 'delivered'))
        with self.assertRaises(AccessError):
            msg.twilio_actual_sender = 'Changed'
        self.service.friendly_name = 'Later name'
        self.assertEqual(msg.twilio_service_name, 'Customer care')
        self.assertFalse(self.events.search([('message_sid', '=', msg.message_sid)]).sender)

    def test_early_sender_and_repeat_before_and_after_matching(self):
        self.api.on_send = lambda row: self.receipt(row['sid'])
        msg = self.send()
        self.assertEqual(msg.status, 'accepted')
        self.events._reconcile()
        self.assertEqual((msg.twilio_actual_sender, msg.status), (PHONE, 'delivered'))
        self.receipt(msg.message_sid, From='44220', MessageStatus='failed')
        self.receipt(msg.message_sid, MessageStatus='sent')
        self.assertEqual((msg.twilio_actual_sender, msg.status), (PHONE, 'delivered'))
        self.assertEqual(len(self.api.changes), 1)

    def test_unsigned_wrong_destination_or_service_never_binds(self):
        msg = self.send()
        sid = msg.message_sid
        self.receipt(sid, MessagingServiceSid='MG' + '8' * 32)
        self.receipt(sid, To=fixture_number(64))
        self.events._ingest(dict(AccountSid=ACCOUNT, MessageSid=sid, MessageStatus='delivered',
                                 MessagingServiceSid=SERVICE, From='Unknown', To=self.customer))
        self.assertFalse(msg.twilio_actual_sender)
        self.assertEqual(msg.status, 'accepted')
        self.receipt(sid, From='')
        self.assertEqual(msg.status, 'delivered')
        self.receipt(sid, From='Connect')
        self.assertEqual(msg.twilio_actual_sender, 'Connect')
        self.receipt(sid, From='44220')
        self.assertEqual(msg.twilio_actual_sender, 'Connect')

    def test_snapshot_recovers_actual_sender_and_rejects_rebinding(self):
        msg = self.send()
        row = self.api.sent[msg.message_sid]
        row.update({'from': '44220', 'status': 'sent'})
        msg.action_twilio_refresh()
        self.assertEqual(msg.twilio_actual_sender, '44220')
        row['from'] = PHONE
        with self.assertRaises(UserError):
            msg.action_twilio_refresh()
        row['from'] = '44220'
        row['messaging_service_sid'] = 'MG' + '0' * 32
        with self.assertRaises(UserError):
            msg.action_twilio_refresh()

    def test_schedule_without_from_and_cancel_under_same_service(self):
        msg = self.send(twilio_send_at=fields.Datetime.now() + timedelta(hours=3))
        self.assertEqual(msg.status, 'scheduled')
        self.assertNotIn('From', self.api.changes[0][2])
        self.assertFalse(msg.twilio_actual_sender)
        with self.assertRaises(UserError):
            self.service.action_unlink_service()
        msg.action_twilio_cancel()
        self.assertEqual(msg.status, 'canceled')
        self.assertEqual(self.api.changes[-1][-1], {'Status': 'canceled'})
        self.assertFalse(msg.twilio_actual_sender)

    def test_sender_from_immediate_response_and_inbound_conversation(self):
        self.api.assigned = PHONE
        target = self.env['res.partner'].create({'name': 'Customer', 'phone': self.customer})
        msg = self.env['connect.message'].send(self.customer, 'Ready', res_model='res.partner', res_id=target.id)
        self.assertEqual(msg.from_number, PHONE)
        incoming = 'SM' + uuid4().hex
        self.messages.sudo()._receive_twilio(dict(
            AccountSid=ACCOUNT, MessagingServiceSid=SERVICE, MessageSid=incoming, SmsStatus='received',
            From=self.customer, To=PHONE, Body='Thank you'), verified=True)
        reply = self.messages.sudo().search([('message_sid', '=', incoming)])
        self.assertEqual((reply.res_model, reply.res_id), ('res.partner', target.id))
        self.assertEqual(reply.twilio_service_name, 'Customer care')

    def test_fixed_alpha_and_specific_caller_id(self):
        member = self.service.sender_ids.filtered(lambda m: m.sid == AI)
        self.settings.write({'twilio_sms_policy': 'fixed', 'twilio_sms_sender_id': member.id})
        msg = self.send()
        self.assertEqual(msg.twilio_actual_sender, 'Connect')
        self.assertEqual(self.api.changes[0][2]['From'], 'Connect')
        self.settings.write({'twilio_sms_policy': 'caller', 'twilio_sms_sender_id': False})
        with self.assertRaises(ValidationError):
            self.send(outgoing_callerid=fixture_number(64))
        msg = self.send(outgoing_callerid=PHONE)
        self.assertEqual(msg.twilio_actual_sender, PHONE)
        self.assertEqual(self.api.changes[-1][2]['From'], PHONE)
        self.assertEqual(len(self.api.changes), 2)

    def test_retry_uses_the_same_service_policy_or_stops(self):
        msg = self.send()
        self.receipt(msg.message_sid, MessageStatus='failed')
        self.settings.twilio_sms_policy = 'caller'
        with self.assertRaises(ValidationError):
            msg.action_retry()
        self.settings.twilio_sms_policy = 'pool'
        msg.action_retry()
        self.assertNotIn('From', self.api.changes[-1][2])
        self.assertEqual(self.api.changes[-1][2]['MessagingServiceSid'], SERVICE)
        self.assertEqual(len(self.api.changes), 2)

    def test_cannot_send_on_inactive_account_or_disabled_verification(self):
        self.settings.twilio_verify_requests = False
        with self.assertRaises(ValidationError):
            self.send()
        self.settings.write({'twilio_verify_requests': True, 'account_sid': OTHER})
        with self.assertRaises(ValidationError):
            self.send()
        self.assertFalse(self.api.changes)

    def test_per_company_and_wrong_service(self):
        other = self.env['res.company'].create({'name': 'Separate business'})
        settings = self.settings.sudo().with_company(other)
        self.assertFalse(settings._delivery_service(False))
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            settings.twilio_sms_service_id = self.service
        self.assertEqual(self.settings._delivery_service(False), self.service)
        with self.assertRaises(UserError):
            self.service.action_unlink_service()
        self.assertFalse(self.api.changes)

    def test_whatsapp_pins_the_business_sender(self):
        self.settings.twilio_wa_service_id = self.service
        sender = self.env['connect.whatsapp_sender'].create({
            'number': WA.split(':')[1], 'twilio_account_sid': ACCOUNT, 'status': 'ONLINE'})
        self.messages.sudo()._receive_twilio(dict(
            AccountSid=ACCOUNT, MessagingServiceSid=SERVICE, MessageSid='SM' + uuid4().hex,
            SmsStatus='received', From='whatsapp:' + self.customer, To=WA, Body='Hello'), verified=True)
        msg = sender.with_user(self.operator).send_whatsapp(self.customer, 'Hello back')
        self.assertEqual(msg.twilio_sender_policy, 'whatsapp')
        self.assertEqual(self.api.changes[-1][2]['From'], WA)
        self.assertEqual(self.api.changes[-1][2]['MessagingServiceSid'], SERVICE)
        self.assertEqual(msg.twilio_actual_sender, sender.number)
        self.api.pool.remove('ChannelSenders')
        self.service.action_read_pool()
        with self.assertRaises(ValidationError):
            sender.with_user(self.operator).send_whatsapp(self.customer, 'Missing sender')
        self.assertEqual(len(self.api.changes), 1)

    def test_wrong_recipient_or_service_in_receipt_is_unconfirmed(self):
        self.api.on_send = lambda row: row.update(messaging_service_sid='MG' + '0' * 32)
        msg = self.send()
        self.assertFalse(msg.message_sid)
        self.assertEqual(msg.status, 'unconfirmed')
        self.assertEqual(msg.messaging_service_sid, SERVICE)
        self.assertEqual(len(self.api.changes), 1)

    def test_no_removal_of_fixed_sender_while_in_use(self):
        member = self.service.sender_ids.filtered(lambda m: m.sid == PN)
        self.settings.write({'twilio_sms_policy': 'fixed', 'twilio_sms_sender_id': member.id})
        self.service.write({'operation': 'remove', 'selected_sender': member.id})
        with self.assertRaises(UserError):
            self.service.action_review_service()
        self.assertFalse(self.api.changes)

    def test_sender_on_second_early_callback_is_retained(self):
        def simulate(row):
            self.receipt(row['sid'], From='')
            self.receipt(row['sid'], From=PHONE)
        self.api.on_send = simulate
        msg = self.send()
        self.assertIn('via Customer care', msg.name)
        self.events._reconcile()
        self.assertEqual(msg.twilio_actual_sender, PHONE)
        self.assertEqual(msg.status, 'delivered')
        self.assertEqual(self.events.search_count([('message_sid', '=', msg.message_sid)]), 1)

    def test_pool_snapshot_rejects_mixed_rcs_until_explicit_selection(self):
        self.api.members['ChannelSenders'].update(sender='rcs:registered', sender_type='RCS')
        self.service.action_read_pool()
        with self.assertRaises(ValidationError):
            self.send()
        self.settings.twilio_sms_policy = 'caller'
        msg = self.send(outgoing_callerid=PHONE)
        self.assertEqual(msg.twilio_actual_sender, PHONE)
        self.assertEqual(len(self.api.changes), 1)
