# -*- coding: utf-8 -*-
"""Inbound SMS / WhatsApp webhooks and delivery reports."""
import json
from unittest.mock import patch

from odoo.tests import HttpCase, tagged

from ..controllers.infobip_webhooks import ConnectInfobipController
from .common import InfobipTestCommon, count_locks


@tagged('at_install', '-post_install')
class TestInfobipMessageReceive(InfobipTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.number = cls.env['connect.infobip.number'].with_context(
            skip_infobip_sync=True).create({
                'phone_number': '+15550001111',
                'number_key': 'NK1',
                'capabilities': 'SMS,VOICE',
            })

    def _inbound_event(self, text='Hi there', message_id='in-1'):
        return {
            'results': [{
                'messageId': message_id,
                'from': '15550002222',
                'to': '15550001111',
                'text': text,
                'cleanText': text,
            }],
            'messageCount': 1,
            'pendingMessageCount': 0,
        }

    def test_receive_sms(self):
        self.env['connect.message']._infobip_receive(self._inbound_event())
        message = self.env['connect.message'].search(
            [('message_sid', '=', 'in-1')], limit=1)
        self.assertTrue(message)
        self.assertEqual(message.status, 'received')
        self.assertEqual(message.direction, 'incoming')
        self.assertEqual(message.from_number, '+15550002222')
        self.assertEqual(message.to_number, '+15550001111')
        self.assertEqual(message.body, 'Hi there')
        self.assertEqual(message.message_type, 'sms')

    def test_receive_routes_to_new_partner(self):
        self.env['connect.infobip.message_configuration'].create({
            'number': self.number.id,
            'destination': 'res.partner',
            'default_values': "{'name': 'SMS Partner'}",
        })
        self.env['connect.message']._infobip_receive(self._inbound_event())
        message = self.env['connect.message'].search(
            [('message_sid', '=', 'in-1')], limit=1)
        self.assertEqual(message.res_model, 'res.partner')
        self.assertTrue(message.res_id)

    def test_receive_threads_on_last_message(self):
        partner = self.env['res.partner'].create({'name': 'Threaded'})
        self.env['connect.message'].sudo().create({
            'message_type': 'sms',
            'from_number': '+15550001111',
            'to_number': '+15550002222',
            'body': 'outbound',
            'status': 'sent',
            'res_model': 'res.partner',
            'res_id': partner.id,
        })
        self.env['connect.message']._infobip_receive(self._inbound_event())
        message = self.env['connect.message'].search(
            [('message_sid', '=', 'in-1')], limit=1)
        self.assertEqual(message.res_model, 'res.partner')
        self.assertEqual(message.res_id, partner.id)

    def test_receive_whatsapp_text(self):
        event = {
            'results': [{
                'messageId': 'wa-1',
                'from': '15550002222',
                'to': '15550001111',
                'message': {'type': 'TEXT', 'text': 'WA hello'},
            }],
        }
        self.env['connect.message']._infobip_receive_whatsapp(event)
        message = self.env['connect.message'].search(
            [('message_sid', '=', 'wa-1')], limit=1)
        self.assertTrue(message)
        self.assertEqual(message.message_type, 'WhatsApp')
        self.assertEqual(message.body, 'WA hello')

    def test_delivery_report_updates_status(self):
        message = self.env['connect.message'].sudo().create({
            'message_type': 'sms',
            'from_number': '+15550001111',
            'to_number': '+15550002222',
            'body': 'outbound',
            'status': 'sent',
            'message_sid': 'dlr-1',
        })
        event = {
            'results': [{
                'messageId': 'dlr-1',
                'status': {'groupName': 'DELIVERED', 'name': 'DELIVERED_TO_HANDSET'},
            }],
        }
        self.env['connect.message']._infobip_process_delivery_report(event)
        self.assertEqual(message.status, 'delivered')

    def test_delivery_report_failure_sets_error(self):
        message = self.env['connect.message'].sudo().create({
            'message_type': 'sms',
            'from_number': '+15550001111',
            'to_number': '+15550002222',
            'body': 'outbound',
            'status': 'sent',
            'message_sid': 'dlr-2',
        })
        event = {
            'results': [{
                'messageId': 'dlr-2',
                'status': {'groupName': 'UNDELIVERABLE',
                           'description': 'Message undeliverable'},
                'error': {'id': 11, 'name': 'EC_ABSENT_SUBSCRIBER',
                          'description': 'Absent Subscriber'},
            }],
        }
        self.env['connect.message']._infobip_process_delivery_report(event)
        self.assertEqual(message.status, 'undeliverable')
        self.assertTrue(message.has_error)
        self.assertEqual(message.error_message, 'Absent Subscriber')

    def test_inbound_batch_survives_invalid_result_and_replay(self):
        Message = self.env['connect.message']
        event = self._inbound_event()
        event['results'].insert(0, None)
        with self.assertLogs('odoo.addons.connect_infobip.models.message', level='ERROR'):
            Message._infobip_receive(event)
        self.assertEqual(Message.search_count([('message_sid', '=', 'in-1')]), 1)
        Message._infobip_receive(self._inbound_event())
        self.assertEqual(Message.search_count([('message_sid', '=', 'in-1')]), 1)

    def test_unlinked_outbound_message_uses_default_routing(self):
        Message = self.env['connect.message']
        Message.create({
            'from_number': '+15550001111', 'to_number': '+15550002222',
            'message_type': 'sms', 'status': 'sent',
        })
        Message._infobip_receive(self._inbound_event())
        incoming = Message.search([('message_sid', '=', 'in-1')])
        self.assertEqual(incoming.res_model, 'res.partner')
        self.assertTrue(incoming.res_id)

    def test_sms_does_not_thread_on_whatsapp(self):
        Message = self.env['connect.message']
        other = self.env['res.partner'].create({'name': 'Different thread'})
        Message.create({
            'from_number': '+15550001111', 'to_number': '+15550002222',
            'message_type': 'WhatsApp', 'status': 'sent',
            'res_model': 'res.partner', 'res_id': other.id,
        })
        Message._infobip_receive(self._inbound_event())
        incoming = Message.search([('message_sid', '=', 'in-1')])
        self.assertTrue(incoming.res_id)
        self.assertNotEqual(incoming.res_id, other.id)

    def test_inbound_text_is_escaped_and_new_contact_is_linked(self):
        self.env['connect.message']._infobip_receive(
            self._inbound_event(text='1 <b>2</b>'))
        message = self.env['connect.message'].search([('message_sid', '=', 'in-1')])
        self.assertEqual(message.partner.id, message.res_id)
        note = self.env['mail.message'].search([('connect_message', '=', message.id)])
        self.assertEqual(note.author_id, message.partner)
        self.assertIn('&lt;b&gt;2&lt;/b&gt;', note.body)

    def test_link_in_the_chatter_stays_intact(self):
        self.env['connect.message']._infobip_receive(
            self._inbound_event(text='Pay at https://example.com/pay?id=5'))
        message = self.env['connect.message'].search([('message_sid', '=', 'in-1')])
        note = self.env['mail.message'].search([('connect_message', '=', message.id)])
        self.assertIn('href="https://example.com/pay?id=5"', note.body)

    def test_reply_belongs_to_the_contact_written_to(self):
        first, second = self.env['res.partner'].create([
            {'name': 'First', 'phone': '+15550002222'},
            {'name': 'Second', 'phone': '+15550002222'}])
        Message = self.env['connect.message']
        for contact in (first, second):
            self.assertEqual(
                Message._infobip_find_partner('+15550002222', contact), contact)
        sent = Message.sudo().create({
            'message_type': 'sms', 'from_number': '+15550001111',
            'to_number': '+15550002222', 'status': 'sent',
            'partner': second.id, 'res_model': 'res.partner', 'res_id': second.id})
        Message._infobip_receive(self._inbound_event())
        reply = Message.search([('message_sid', '=', 'in-1')])
        self.assertEqual((reply.partner, reply.res_id), (sent.partner, second.id))

    def test_failed_routing_keeps_the_message(self):
        def fail(records, *args, **kwargs):
            records.env.cr.execute('SELECT 1/0')

        with patch.object(type(self.env['res.partner']), 'create_record_from_message',
                          autospec=True, side_effect=fail), \
                self.assertLogs('odoo.addons.connect_infobip.models.message', level='WARNING'), \
                self.assertLogs('odoo.sql_db', level='ERROR'):
            self.env['connect.message']._infobip_receive(self._inbound_event())
        message = self.env['connect.message'].search([('message_sid', '=', 'in-1')])
        self.assertTrue(message)
        self.assertFalse(message.res_id)

    def test_whatsapp_button_reply_keeps_its_title(self):
        values = self.env['connect.message']._infobip_whatsapp_values({
            'messageId': 'wa-2', 'from': '15550002222', 'to': '15550001111',
            'message': {'type': 'INTERACTIVE_BUTTON_REPLY', 'id': '1', 'title': 'Yes'}})
        self.assertEqual(values['body'], 'Yes')

    def test_whatsapp_message_without_text_is_not_empty(self):
        for content, body in [
            ({'type': 'LOCATION', 'latitude': 0, 'longitude': 2.5, 'name': 'Office',
              'url': 'https://example.com/office'},
             'Office, 0, 2.5, https://example.com/office'),
            ({'type': 'REACTION', 'emoji': '\U0001F44D', 'action': 'ADDED'}, '\U0001F44D'),
            ({'type': 'CONTACT', 'contacts': []}, '[CONTACT]'),
        ]:
            values = self.env['connect.message']._infobip_whatsapp_values({
                'messageId': 'wa-3', 'from': '15550002222', 'to': '15550001111',
                'message': content})
            self.assertEqual(values['body'], body)
            self.assertNotIn('media_url', values)

    def test_reply_never_threads_on_a_ledger_message(self):
        Message = self.env['connect.message'].sudo()
        source = Message.create({
            'message_type': 'sms', 'status': 'received',
            'from_number': '+15550002222', 'to_number': '+15550001111'})
        Message.create({
            'message_type': 'sms', 'status': 'sent', 'sender_user': self.env.user.id,
            'from_number': '+15550001111', 'to_number': '+15550002222',
            'res_model': 'connect.message', 'res_id': source.id})
        reply = Message._infobip_dispatch_inbound({
            'message_sid': 'reply-1', 'message_type': 'sms', 'status': 'received',
            'from_number': '+15550002222', 'to_number': '+15550001111', 'body': 'Hi'})
        self.assertEqual(reply.res_model, 'res.partner')
        self.assertEqual(reply.partner.id, reply.res_id)

    def test_late_pending_report_keeps_the_final_status(self):
        message = self.env['connect.message'].sudo().create({
            'message_type': 'sms', 'from_number': '+15550001111',
            'to_number': '+15550002222', 'status': 'sent', 'message_sid': 'dlr-3'})
        for group in ('DELIVERED', 'PENDING'):
            self.env['connect.message']._infobip_process_delivery_report({
                'results': [{'messageId': 'dlr-3', 'status': {'groupName': group}}]})
        self.assertEqual(message.status, 'delivered')

    def test_failure_reason_and_note_come_from_the_right_sender(self):
        senders = self.env['connect.infobip.whatsapp_sender'].create([
            {'number': '+15550001110'}, {'number': '+15550001111'}])
        partner = self.env['res.partner'].create({'name': 'Customer'})
        message = self.env['connect.message'].sudo().create({
            'message_type': 'WhatsApp', 'from_number': senders[1].number,
            'to_number': '+15550002222', 'status': 'sent', 'message_sid': 'dlr-4',
            'res_model': 'res.partner', 'res_id': partner.id})
        event = {'results': [{
            'messageId': 'dlr-4',
            'status': {'groupName': 'REJECTED', 'id': 6, 'description': 'Network is forbidden'},
            'error': {'id': 0, 'name': 'NO_ERROR', 'description': 'No Error'}}]}
        # Infobip can repeat a report.
        for _attempt in range(2):
            self.env['connect.message']._infobip_process_delivery_report(event)
        self.assertEqual((message.error_code, message.error_message),
                         ('6', 'Network is forbidden'))
        note = self.env['mail.message'].search([
            ('model', '=', 'res.partner'), ('res_id', '=', partner.id),
            ('message_type', '=', 'WhatsApp')])
        self.assertEqual(len(note), 1)
        self.assertEqual(note.notification_ids.sms_number, senders[1].number)

    def test_webhook_user_can_process_messages_and_reports(self):
        self.env['connect.infobip.message_configuration'].create({
            'number': self.number.id, 'default_values': "{'name': 'Web lead'}"})
        Message = self.env['connect.message'].with_user(
            self.env.ref('connect.user_connect_webhook'))
        # The first message creates the contact, the reply follows the thread.
        Message._infobip_receive(self._inbound_event())
        received = self.env['connect.message'].search([('message_sid', '=', 'in-1')])
        self.assertEqual(received.partner.name, 'Web lead')
        self.env['connect.infobip.whatsapp_sender'].create({'number': '+15550001111'})
        sent = self.env['connect.message'].sudo().create({
            'message_type': 'WhatsApp', 'from_number': '+15550001111',
            'to_number': '+15550002222', 'status': 'sent', 'message_sid': 'wa-out',
            'res_model': 'res.partner', 'res_id': received.partner.id})
        Message._infobip_receive_whatsapp({'results': [{
            'messageId': 'wa-in', 'from': '15550002222', 'to': '15550001111',
            'message': {'type': 'TEXT', 'text': 'Hello'}}]})
        reply = self.env['connect.message'].search([('message_sid', '=', 'wa-in')])
        self.assertEqual(reply.res_id, received.partner.id)
        self.assertTrue(self.env['mail.message'].search_count(
            [('connect_message', '=', reply.id)]))
        Message._infobip_process_delivery_report({'results': [{
            'messageId': 'wa-out', 'status': {'groupName': 'UNDELIVERABLE'}}]})
        self.assertEqual(sent.status, 'undeliverable')
        self.assertTrue(self.env['mail.message'].search_count([
            ('model', '=', 'res.partner'), ('res_id', '=', received.partner.id),
            ('body', 'ilike', 'Failed to send this WhatsApp message')]))

    def test_message_lock_keys(self):
        keys = ConnectInfobipController._message_lock_keys
        event = {'results': [
            {'messageId': 'in-1', 'from': '15550002222'}, {'messageId': 'in-2'}, None]}
        self.assertEqual(keys(event, 'from'), ['15550002222', 'in-2'])
        self.assertEqual(keys(event, 'messageId'), ['in-1', 'in-2'])
        for event in ({}, {'results': None}, {'results': {'messageId': 'in-1'}}):
            self.assertEqual(keys(event, 'from'), [])


@tagged('post_install', '-at_install')
class TestInfobipMessageRoutes(InfobipTestCommon, HttpCase):

    def test_deliveries_of_one_message_take_turns(self):
        """Overlapping deliveries would both miss the stored message."""
        Message = self.env['connect.message']
        sms = {'messageId': 'in-lock', 'from': '15550002222', 'to': '15550001111'}
        whatsapp = dict(sms, message={'type': 'TEXT', 'text': 'Hi'})
        for path, method, result, message_type in (
                ('message', '_infobip_receive', dict(sms, text='Hi'), 'sms'),
                ('whatsapp', '_infobip_receive_whatsapp', whatsapp, 'WhatsApp')):
            original = getattr(type(Message), method)
            held = []

            def receive(records, event):
                held.append(count_locks(records.env.cr, '15550002222'))
                return original(records, event)

            with patch.object(type(Message), method, autospec=True, side_effect=receive):
                for _attempt in range(2):
                    response = self.url_open(
                        '/infobip/webhook/' + path, data=json.dumps({'results': [result]}),
                        headers={'Content-Type': 'application/json'})
                    self.assertEqual(response.status_code, 200)
            self.assertEqual(held, [1, 1])
            self.assertEqual(count_locks(self.env.cr, '15550002222'), 0)
            self.assertEqual(Message.search_count([
                ('message_sid', '=', 'in-lock'), ('message_type', '=', message_type)]), 1)
