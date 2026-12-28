# -*- coding: utf-8 -*-
"""Messages API tests: send, inbound webhook mapping, delivery status
(ADR-149)."""
from unittest.mock import MagicMock, patch

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.tools import mute_logger

from odoo.addons.connect import compat

from .common import VonageTestCommon


def inbound_message(message_uuid='msg-in-1', from_='15550002222',
                    to='15550001111', channel='sms', text='Hello Odoo',
                    **kwargs):
    params = {
        'message_uuid': message_uuid,
        'from': from_,
        'to': to,
        'channel': channel,
        'message_type': 'text',
        'text': text,
        'timestamp': '2026-07-11T10:00:00Z',
    }
    params.update(kwargs)
    return params


@tagged('at_install', '-post_install')
class TestVonageMessage(VonageTestCommon):

    def test_retry_checks_original_provider_before_dispatch(self):
        message = self.env['connect.message'].sudo().create({
            'from_number': '+15550001111', 'to_number': '+15550002222',
            'status': 'failed', 'message_type': 'sms', 'body': 'Test',
            'sender_user': self.env.user.id,
        }).with_user(self.env.user)
        with patch.object(type(message), 'send') as send:
            with patch.object(type(message), '_check_retry_provider',
                              side_effect=ValidationError('Original provider')) as guard:
                with self.assertRaisesRegex(ValidationError, 'Original provider'):
                    message.action_retry()
                guard.assert_called_once_with('vonage')
                send.assert_not_called()
            with patch.object(type(self.env['connect.settings']), '_get_message_provider',
                              return_value='another-provider'):
                message.action_retry()
                send.assert_not_called()
            message.action_retry()
            send.assert_called_once_with(
                recipient='+15550002222', body='Test', res_id=None, res_model=None,
                outgoing_callerid='+15550001111')

    def test_send_sms(self):
        response = MagicMock()
        response.message_uuid = 'msg-out-1'
        with self.mock_vonage_client() as client:
            client.messages.send.return_value = response
            self.env['connect.message'].send(
                '+15550002222', 'Test body',
                outgoing_callerid='+15550001111')
        sms = client.messages.send.call_args[0][0]
        self.assertEqual(sms.to, '15550002222')
        self.assertEqual(sms.from_, '15550001111')
        self.assertEqual(sms.text, 'Test body')
        message = self.env['connect.message'].search(
            [('message_sid', '=', 'msg-out-1')])
        self.assertTrue(message)
        self.assertEqual(message.direction, 'outgoing')
        self.assertEqual(message.status, 'sent')
        self.assertEqual(message.partner, self.partner)

    def test_single_recipient_composer_uses_vonage(self):
        self.env['connect.vonage.number'].create({'phone_number': '+15550001111'})
        wizard = self.env['sms.composer'].with_context(
            default_vonage_callerid='+15550001111').new({
                'composition_mode': 'comment',
                'res_model': 'res.partner',
                'res_id': self.partner.id,
                'recipient_single_number_itf': '+14155550101',
                'body': 'Sent from Odoo',
            })
        with self.mock_vonage_client() as client:
            client.messages.send.return_value.message_uuid = 'sms-composer-test'
            wizard._action_send_sms()
        sms = client.messages.send.call_args.args[0]
        self.assertEqual((sms.to, sms.from_), ('14155550101', '15550001111'))
        self.assertEqual(self.env['connect.message'].search([
            ('message_sid', '=', 'sms-composer-test')]).res_id, self.partner.id)

    def test_twilio_dispatch_with_vonage_installed(self):
        if 'connect.twilio.number' not in self.env:
            self.skipTest('Requires Twilio and Vonage together')
        user = self.env.user.connect_user
        user.write({'originate_provider': 'twilio', 'message_provider': 'twilio'})
        # Stub the selected adapter before the network boundary on both
        # versions of the Twilio delivery pipeline.
        messages = self.env['connect.message']
        delivery = '_twilio_send' if hasattr(messages, '_twilio_send') else 'client_send'
        for model, method, action in (
            (self.settings, 'get_client',
             lambda: self.settings.originate_call('+15550002222')),
            (messages, delivery,
             lambda: messages.send(
                 '+15550002222', 'Twilio route', outgoing_callerid='+15550001111')),
        ):
            with patch.object(
                type(model), method, side_effect=RuntimeError('Reached Twilio')
            ), self.assertRaisesRegex(RuntimeError, 'Reached Twilio'):
                action()

    def test_receive_sms(self):
        self.env['connect.message']._receive_vonage(inbound_message())
        message = self.env['connect.message'].search(
            [('message_sid', '=', 'msg-in-1')])
        self.assertTrue(message)
        self.assertEqual(message.from_number, '+15550002222')
        self.assertEqual(message.to_number, '+15550001111')
        self.assertEqual(message.body, 'Hello Odoo')
        self.assertEqual(message.status, 'received')
        self.assertEqual(message.direction, 'incoming')
        self.assertEqual(message.partner, self.partner)

    def test_receive_sms_retry_is_idempotent(self):
        params = inbound_message(message_uuid='msg-retry-1')
        self.env['connect.message']._receive_vonage(params)
        self.env['connect.message']._receive_vonage(params)
        messages = self.env['connect.message'].search(
            [('message_sid', '=', 'msg-retry-1')])
        self.assertEqual(len(messages), 1)

    def test_receive_whatsapp_image(self):
        params = inbound_message(
            message_uuid='msg-in-2', channel='whatsapp',
            message_type='image', text=False,
            image={'url': 'https://api.example.com/img.jpg',
                   'caption': 'Look at this'})
        Partner = type(self.env['res.partner'])
        with patch.object(Partner, 'message_post', autospec=True,
                          side_effect=Partner.message_post) as post:
            self.env['connect.message']._receive_vonage(params)
        # Emails to followers are built from the posted body.
        self.assertIn('https://api.example.com/img.jpg', post.call_args.kwargs['body'])
        message = self.env['connect.message'].search(
            [('message_sid', '=', 'msg-in-2')])
        self.assertEqual(message.message_type, 'WhatsApp')
        self.assertEqual(
            message.media_url, 'https://api.example.com/img.jpg')
        self.assertEqual(message.num_media, 1)
        self.assertEqual(message.body, 'Look at this')
        note = self.env['mail.message'].search([('connect_message', '=', message.id)])
        self.assertIn('<img', note.body)

    def test_update_message_status(self):
        message = self.env['connect.message'].create({
            'message_sid': 'msg-st-1',
            'from_number': '+15550001111',
            'to_number': '+15550002222',
            'status': 'sent',
        })
        self.env['connect.message']._vonage_update_message_status({
            'message_uuid': 'msg-st-1',
            'status': 'delivered',
        })
        self.assertEqual(message.status, 'delivered')

    def test_update_message_status_error(self):
        message = self.env['connect.message'].create({
            'message_sid': 'msg-st-2',
            'from_number': '+15550001111',
            'to_number': '+15550002222',
            'status': 'sent',
        })
        self.env['connect.message']._vonage_update_message_status({
            'message_uuid': 'msg-st-2',
            'status': 'rejected',
            'error': {'type': 1330, 'title': 'Not a mobile number'},
        })
        self.assertEqual(message.status, 'failed')
        self.assertTrue(message.has_error)
        self.assertEqual(message.error_message, 'Not a mobile number')

    def test_update_status_unknown_message(self):
        result = self.env['connect.message']._vonage_update_message_status({
            'message_uuid': 'msg-does-not-exist',
            'status': 'delivered',
        })
        self.assertFalse(result)

    def _outgoing(self, sid, **vals):
        return self.env['connect.message'].sudo().create(dict({
            'message_sid': sid, 'from_number': '+15550001111',
            'to_number': '+15550002222', 'status': 'sent',
            'message_type': 'sms'}, **vals))

    def test_status_never_moves_back(self):
        message = self._outgoing('msg-order')
        update = self.env['connect.message']._vonage_update_message_status
        for status, expected in (
                ('submitted', 'sent'), ('delivered', 'delivered'),
                ('submitted', 'delivered'), ('read', 'read'),
                ('delivered', 'read')):
            update({'message_uuid': 'msg-order', 'status': status})
            self.assertEqual(message.status, expected)

    def test_status_error_uses_code_and_detail(self):
        message = self._outgoing('msg-error')
        self.env['connect.message']._vonage_update_message_status({
            'message_uuid': 'msg-error', 'status': 'rejected',
            'error': {'type': 'https://developer.vonage.com/api-errors/messages#1000',
                      'title': 1000, 'detail': 'Throttled'}})
        self.assertEqual(
            (message.status, message.error_code, message.error_message),
            ('failed', '1000', 'Throttled'))

    def test_sent_message_survives_a_failed_note(self):
        Partner = type(self.env['res.partner'])
        with self.mock_vonage_client() as client, patch.object(
            Partner, 'message_post', autospec=True, side_effect=ValueError('Chatter')
        ), mute_logger('odoo.addons.connect_vonage.models.message'):
            client.messages.send.return_value.message_uuid = 'msg-note'
            self.env['connect.message'].send(
                '+15550002222', 'Body', res_id=self.partner.id,
                res_model='res.partner', outgoing_callerid='+15550001111')
        self.assertTrue(self.env['connect.message'].search(
            [('message_sid', '=', 'msg-note')]))

    def test_send_normalizes_the_recipient(self):
        with self.mock_vonage_client() as client:
            for index, recipient in enumerate(
                    ('+1 (555) 000-2222', '0015550002222', '15550002222')):
                sid = 'msg-format-{}'.format(index)
                client.messages.send.return_value.message_uuid = sid
                self.env['connect.message'].send(
                    recipient, 'Body', outgoing_callerid='+15550001111')
                self.assertEqual(self.env['connect.message'].search(
                    [('message_sid', '=', sid)]).to_number, '+15550002222')

    def test_send_drops_the_trunk_zero(self):
        with self.mock_vonage_client() as client:
            client.messages.send.return_value.message_uuid = 'msg-trunk'
            self.env['connect.message'].send(
                '+44 (0)20 7946 0000', 'Body', outgoing_callerid='+15550001111')
        self.assertEqual(client.messages.send.call_args.args[0].to, '442079460000')

    def test_receipt_waits_for_the_sent_message(self):
        with self.mock_vonage_client() as client:
            client.messages.send.return_value.message_uuid = 'msg-lock'
            self.env['connect.message'].send(
                '+15550002222', 'Body', outgoing_callerid='+15550001111')
        # The same key as _event_lock() in the webhook controller.
        self.env.cr.execute("""
            SELECT count(*) FROM pg_locks
             WHERE locktype = 'advisory' AND pid = pg_backend_pid()
               AND classid::bigint = hashtext('connect_vonage.webhook')::bigint & 4294967295
               AND objid::bigint = hashtext('msg-lock')::bigint & 4294967295
        """)
        self.assertEqual(self.env.cr.fetchone()[0], 1)

    def test_send_checks_the_sender(self):
        plain = new_test_user(self.env, login='vonage_sms_plain')
        with self.mock_vonage_client() as client, patch.object(
            type(self.env['connect.settings']), '_get_message_provider',
            autospec=True, return_value='vonage',
        ):
            with self.assertRaises(AccessError):
                self.env['connect.message'].with_user(plain).send(
                    '+15550002222', 'Body', outgoing_callerid='+15550001111')
            connect_user = self._create_connect_user('vonage_sms_user')
            hidden = self.env['ir.config_parameter'].sudo().search([], limit=1)
            with self.assertRaises(AccessError):
                self.env['connect.message'].with_user(connect_user.user).send(
                    '+15550002222', 'Body', res_id=hidden.id, res_model=hidden._name,
                    outgoing_callerid='+15550001111')
            client.messages.send.assert_not_called()

    def test_retry_shows_user_errors(self):
        message = self._outgoing('msg-retry-error', status='failed')
        with patch.object(type(message), 'send', autospec=True,
                          side_effect=UserError('No access')):
            with self.assertRaisesRegex(UserError, 'No access'):
                message.action_retry()

    def test_composer_ignores_a_sender_of_another_provider(self):
        wizard = self.env['sms.composer'].with_context(
            default_vonage_callerid='+15550007777').new({
                'composition_mode': 'comment', 'res_model': 'res.partner',
                'res_id': self.partner.id,
                'recipient_single_number_itf': '+14155550101', 'body': 'Reply'})
        with patch.object(type(self.env['connect.message']), 'send',
                          autospec=True) as send:
            wizard._action_send_sms()
        self.assertIsNone(send.call_args.kwargs['outgoing_callerid'])

    def test_receive_mms_reaches_the_chatter(self):
        self.env['connect.message']._receive_vonage(inbound_message(
            message_uuid='msg-mms', channel='mms', message_type='image', text=None,
            image={'url': 'https://api.example.com/img.jpg'}))
        message = self.env['connect.message'].search([('message_sid', '=', 'msg-mms')])
        self.assertEqual((message.message_type, message.body or ''), ('mms', ''))
        note = self.env['mail.message'].search([
            ('model', '=', 'res.partner'), ('res_id', '=', self.partner.id),
            ('message_type', '=', 'sms')], order='id desc', limit=1)
        self.assertEqual(note.connect_message, message)
        self.assertNotIn('None', note.body)
        self.assertIn('src="https://api.example.com/img.jpg"', note.body)

    def test_links_in_the_chatter_stay_intact(self):
        text = 'Pay at https://example.com/pay?id=5'
        self.env['connect.message']._receive_vonage(
            inbound_message(message_uuid='msg-link-in', text=text))
        with self.mock_vonage_client() as client:
            client.messages.send.return_value.message_uuid = 'msg-link-out'
            self.env['connect.message'].send(
                '+15550002222', text, res_id=self.partner.id,
                res_model='res.partner', outgoing_callerid='+15550001111')
        notes = self.env['mail.message'].search([
            ('model', '=', 'res.partner'), ('res_id', '=', self.partner.id),
            ('message_type', '=', 'sms')])
        self.assertEqual(len(notes), 2)
        for note in notes:
            self.assertIn('href="https://example.com/pay?id=5"', note.body)

    def test_reply_belongs_to_the_contact_written_to(self):
        second = self.env['res.partner'].create({
            'name': 'Same number', 'phone': self.partner.phone})
        for contact in (self.partner, second):
            self._outgoing('msg-to-%s' % contact.id, partner=contact.id,
                           res_model='res.partner', res_id=contact.id)
            # Both messages have the creation date of this transaction.
            uuid = 'msg-reply-%s' % contact.id
            self.env['connect.message']._receive_vonage(inbound_message(
                message_uuid=uuid, context={'message_uuid': 'msg-to-%s' % contact.id}))
            reply = self.env['connect.message'].search([('message_sid', '=', uuid)])
            self.assertEqual((reply.partner, reply.res_id), (contact, contact.id))

    def test_sent_message_belongs_to_the_contact_written_to(self):
        second = self.env['res.partner'].create({
            'name': 'Same number', 'phone': self.partner.phone})
        for contact in (self.partner, second):
            with self.mock_vonage_client() as client:
                client.messages.send.return_value.message_uuid = 'msg-of-%s' % contact.id
                message = self.env['connect.message'].send(
                    '+15550002222', 'Body', res_id=contact.id,
                    res_model='res.partner', outgoing_callerid='+15550001111')
            self.assertEqual(message.partner, contact)

    def test_media_link_stays_out_of_the_debug_log(self):
        self.settings.set_param('debug_mode', True)
        self.env['connect.message']._receive_vonage(inbound_message(
            message_uuid='msg-debug', message_type='image', text=None,
            image={'url': 'https://api.example.com/private.jpg', 'caption': 'Look'}))
        logs = self.env['connect.debug'].sudo().search(
            [('message', 'like', 'Receive message:')], order='id desc', limit=1)
        self.assertIn('msg-debug', logs.message)
        self.assertNotIn('private.jpg', logs.message)

    def test_receive_whatsapp_content(self):
        values = self.env['connect.message'].get_vonage_message_values
        for content_type, content, body in (
                ('reply', {'id': 'slot-1', 'title': '9am'}, '9am'),
                ('button', {'payload': 'yes', 'text': 'Yes'}, 'Yes'),
                ('location', {'lat': 1.5, 'long': 2.5, 'name': 'Office'},
                 'Office\n1.5, 2.5'),
                ('unsupported', None, '')):
            params = inbound_message(channel='whatsapp', message_type=content_type, text=None)
            params[content_type] = content
            self.assertEqual(values(params)['body'], body)

    def test_receive_links_a_new_contact(self):
        webhook_user = self.env.ref('connect.user_connect_webhook')
        self.env['connect.message'].with_user(webhook_user)._receive_vonage(
            inbound_message(message_uuid='msg-new', from_='14155550188'))
        message = self.env['connect.message'].search([('message_sid', '=', 'msg-new')])
        self.assertEqual(message.partner.phone, '+14155550188')
        self.assertEqual(message.res_id, message.partner.id)

    def test_receive_after_the_linked_app_was_removed(self):
        previous = self._outgoing('msg-old')
        self.env.cr.execute(
            "UPDATE connect_message SET res_model = 'x.removed', res_id = 1 WHERE id = %s",
            (previous.id,))
        compat.invalidate_recordset(previous, ['res_model', 'res_id'], flush=False)
        self.env['connect.message']._receive_vonage(inbound_message(message_uuid='msg-removed'))
        message = self.env['connect.message'].search([('message_sid', '=', 'msg-removed')])
        self.assertEqual((message.res_model, message.res_id), ('res.partner', self.partner.id))

    def test_receive_survives_routing_and_reports_storage_errors(self):
        Message = self.env['connect.message']
        Partner = type(self.env['res.partner'])

        def database_error(records, *args, **kwargs):
            records.env.cr.execute('SELECT 1/0')

        with patch.object(Partner, 'create_record_from_message', autospec=True,
                          side_effect=database_error), mute_logger(
                'odoo.sql_db', 'odoo.addons.connect_vonage.models.message'):
            Message._receive_vonage(inbound_message(
                message_uuid='msg-route', from_='14155550189'))
        self.assertTrue(Message.search([('message_sid', '=', 'msg-route')]))
        with patch.object(type(Message), 'create', autospec=True,
                          side_effect=ValueError('Storage')):
            with self.assertRaisesRegex(ValueError, 'Storage'):
                Message._receive_vonage(inbound_message(message_uuid='msg-storage'))

    def test_vonage_numbers_are_owned_addresses(self):
        self.env['connect.vonage.number'].create({'phone_number': '+15550001111'})
        message = self._outgoing('msg-owned')
        message.status = 'delivered'
        self.assertEqual(message.direction, 'outgoing')
