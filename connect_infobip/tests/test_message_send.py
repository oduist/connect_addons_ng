# -*- coding: utf-8 -*-
"""connect.message.send() via /sms/2/text/advanced (mocked HTTP)."""
from unittest.mock import patch

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged

from .common import InfobipTestCommon, count_locks, make_response

REQUESTS_PATH = 'odoo.addons.connect_infobip.models.settings.requests.request'


@tagged('at_install', '-post_install')
class TestInfobipMessageSend(InfobipTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.callerid = cls.env['connect.infobip.outgoing_callerid'].create({
            'number': '+15550001111',
            'friendly_name': 'Main',
            'is_default': True,
        })
        # send() resolves the sender from env.user.connect_user.
        cls.env['connect.user'].with_context(no_clear_cache=True).create({
            'user': cls.env.user.id,
            'message_provider': 'infobip',
            'infobip_outgoing_callerid': cls.callerid.id,
        })

    def _send_response(self, group_name='PENDING'):
        return make_response(
            json_data={
                'bulkId': 'bulk-1',
                'messages': [{
                    'to': '15550002222',
                    'messageId': 'msg-1',
                    'status': {'groupId': 1, 'groupName': group_name,
                               'id': 26, 'name': 'PENDING_ACCEPTED'},
                }],
            },
            content=b'{"messages": []}')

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
                guard.assert_called_once_with('infobip')
                send.assert_not_called()
            with patch.object(type(self.env['connect.settings']), '_get_message_provider',
                              return_value='another-provider'):
                message.action_retry()
                send.assert_not_called()
            message.action_retry()
            send.assert_called_once_with(
                recipient='+15550002222', body='Test', res_id=None, res_model=None,
                outgoing_callerid='+15550001111')

    def test_send_creates_message(self):
        with patch(REQUESTS_PATH) as mock_request:
            mock_request.return_value = self._send_response()
            self.env['connect.message'].send('+15550002222', 'Hello!')
        message = self.env['connect.message'].search(
            [('message_sid', '=', 'msg-1')], limit=1)
        self.assertTrue(message)
        self.assertEqual(message.status, 'sent')
        self.assertEqual(message.from_number, '+15550001111')
        self.assertEqual(message.to_number, '+15550002222')
        self.assertEqual(message.infobip_bulk_id, 'bulk-1')
        self.assertEqual(message.direction, 'outgoing')
        # The API payload carries MSISDNs without the + prefix and a
        # per-send DLR notifyUrl (ADR-036).
        args, kwargs = mock_request.call_args
        payload = kwargs['json']['messages'][0]
        self.assertEqual(payload['from'], '15550001111')
        self.assertEqual(payload['destinations'][0]['to'], '15550002222')
        self.assertIn('/infobip/webhook/message_status', payload['notifyUrl'])

    def test_delivery_report_waits_for_the_sent_message(self):
        with patch(REQUESTS_PATH, return_value=self._send_response()):
            self.env['connect.message'].send('+15550002222', 'Hello!')
        self.assertEqual(count_locks(self.env.cr, 'msg-1'), 1)
        sender = self.env['connect.infobip.whatsapp_sender'].create({'number': '+15550004444'})
        self.env['connect.message'].sudo().create({
            'message_type': 'WhatsApp', 'status': 'received',
            'from_number': '+15550002222', 'to_number': sender.number})
        with patch(REQUESTS_PATH, return_value=make_response(
                json_data={'messageId': 'wa-lock'})):
            sender.send_whatsapp('+15550002222', 'Hello!')
        self.assertEqual(count_locks(self.env.cr, 'wa-lock'), 1)

    def test_send_rejected_marks_error(self):
        with patch(REQUESTS_PATH) as mock_request:
            mock_request.return_value = self._send_response(
                group_name='REJECTED')
            self.env['connect.message'].send('+15550002222', 'Hello!')
        message = self.env['connect.message'].search(
            [('message_sid', '=', 'msg-1')], limit=1)
        self.assertEqual(message.status, 'rejected')
        self.assertTrue(message.has_error)

    def test_address_history_and_composer_use_different_scopes(self):
        source = self.env['connect.infobip.number'].with_context(skip_infobip_sync=True).create({
            'phone_number': '+15550003333', 'number_key': 'infobip-choices', 'capabilities': 'SMS'})
        sender = self.env['connect.infobip.whatsapp_sender'].create({'number': '+15550004444'})
        self.assertTrue({source.phone_number, sender.number}.issubset(
            self.env['connect.message']._owned_message_addresses()))
        wizard = self.env['sms.composer']
        initial = wizard.with_context(default_composition_mode='comment', default_res_model='res.partner')
        spec = {name: {} for name in ('composition_mode', 'res_model', 'infobip_can_send_sms')}
        self.assertTrue(initial.onchange({}, [], spec)['value']['infobip_can_send_sms'])
        self.assertIn(source.phone_number, dict(wizard._list_all_numbers()))
        with patch.object(type(self.env['connect.settings']), '_get_message_provider',
                          return_value='another-provider'):
            self.assertFalse(wizard.new({}).infobip_can_send_sms)
            self.assertNotIn(source.phone_number, dict(wizard._list_all_numbers()))

    def test_send_without_callerid_raises(self):
        self.env.user.connect_user.infobip_outgoing_callerid = False
        with self.assertRaises(ValidationError):
            self.env['connect.message'].send('+15550002222', 'Hello!')

    def test_accepted_sms_survives_a_failed_note(self):
        partner = self.env['res.partner'].create({'name': 'Customer'})
        Message = self.env['connect.message']
        with patch(REQUESTS_PATH, return_value=self._send_response()), \
                patch.object(type(Message), '_infobip_post_note',
                             autospec=True, side_effect=ValueError('Note')), \
                self.assertLogs('odoo.addons.connect_infobip.models.message', level='ERROR'):
            message = Message.send('+1 (555) 000-2222', 'Hello!',
                                   res_id=partner.id, res_model='res.partner')
        self.assertTrue(message.exists())
        self.assertEqual(message.to_number, '+15550002222')

    def test_message_belongs_to_the_contact_written_to(self):
        contacts = self.env['res.partner'].create([
            {'name': name, 'phone': '+15550002222'} for name in ('First', 'Second')])
        sender = self.env['connect.infobip.whatsapp_sender'].create({'number': '+15550004444'})
        self.env['connect.message'].sudo().create({
            'message_type': 'WhatsApp', 'status': 'received',
            'from_number': '+15550002222', 'to_number': sender.number})
        for contact in contacts:
            link = {'res_model': 'res.partner', 'res_id': contact.id}
            with patch(REQUESTS_PATH, return_value=self._send_response()):
                sms = self.env['connect.message'].send('+15550002222', 'Hello!', **link)
            with patch(REQUESTS_PATH, return_value=make_response(
                    json_data={'messageId': 'wa-shared'})):
                whatsapp = sender.send_whatsapp('+15550002222', 'Hello!', **link)
            self.assertEqual((sms.partner, whatsapp.partner), (contact, contact))

    def test_note_shows_the_text_as_typed(self):
        partner = self.env['res.partner'].create({'name': 'Customer'})
        with patch(REQUESTS_PATH, return_value=self._send_response()):
            self.env['connect.message'].send(
                '+15550002222', '1 <b>2</b>', res_id=partner.id, res_model='res.partner')
        self.assertIn('&lt;b&gt;2&lt;/b&gt;', partner.message_ids[0].body)

    def test_api_error_and_missing_id_are_reported(self):
        for response, reason in [
            (make_response(400, {'requestError': {'serviceException': {'text': 'Bad sender'}}}),
             'Bad sender'),
            (make_response(json_data={'messages': []}), 'message ID'),
        ]:
            with patch(REQUESTS_PATH, return_value=response), \
                    self.assertRaisesRegex(ValidationError, reason):
                self.env['connect.message'].send('+15550002222', 'Hello!')

    def test_whatsapp_retry_never_sends_an_sms(self):
        sender = self.env['connect.infobip.whatsapp_sender'].create({'number': '+15550004444'})
        message = self.env['connect.message'].sudo().create({
            'from_number': sender.number, 'to_number': '+15550002222', 'body': 'Test',
            'status': 'undeliverable', 'message_type': 'WhatsApp',
            'sender_user': self.env.user.id})
        self.assertTrue(message.infobip_can_retry)
        with patch.object(type(message), 'send', autospec=True) as sms, \
                patch.object(type(sender), 'send_whatsapp', autospec=True) as whatsapp:
            message.action_retry()
        sms.assert_not_called()
        whatsapp.assert_called_once_with(
            sender, '+15550002222', 'Test', res_model=None, res_id=None)

    def test_recipient_is_stored_like_an_inbound_number(self):
        for typed, stored in [
            ('1 555 000 2222', '+15550002222'),
            ('0044 20 7946 0018', '+442079460018'),
            ('+44 (0)20 7946 0018', '+442079460018'),
        ]:
            with patch(REQUESTS_PATH, return_value=self._send_response()):
                message = self.env['connect.message'].send(typed, 'Hello!')
            self.assertEqual(message.to_number, stored)

    def _failed_sms(self, **values):
        return self.env['connect.message'].sudo().create({
            'from_number': '+15550001111', 'to_number': '+15550002222',
            'status': 'undeliverable', 'message_type': 'sms', 'body': 'Test',
            'sender_user': self.env.user.id, **values})

    def test_retry_ignores_the_model_of_an_uninstalled_module(self):
        message = self._failed_sms(res_model='removed.model', res_id=1)
        with patch(REQUESTS_PATH, return_value=self._send_response()):
            message.action_retry()
        self.assertTrue(self.env['connect.message'].search([('message_sid', '=', 'msg-1')]))

    def test_retry_does_not_link_a_deleted_record(self):
        partner = self.env['res.partner'].create({'name': 'Customer'})
        message = self._failed_sms(res_model='res.partner', res_id=partner.id)
        partner.unlink()
        with patch(REQUESTS_PATH, return_value=self._send_response()):
            message.action_retry()
        retried = self.env['connect.message'].search([('message_sid', '=', 'msg-1')])
        self.assertTrue(retried)
        self.assertFalse(retried.res_model or retried.res_id)

    def test_sms_from_the_ledger_continues_on_the_linked_record(self):
        partner = self.env['res.partner'].create({'name': 'Customer'})
        source = self.env['connect.message'].sudo().create({
            'from_number': '+15550002222', 'to_number': '+15550001111',
            'status': 'received', 'message_type': 'sms', 'partner': partner.id})
        for link in ({}, {'res_model': 'res.partner', 'res_id': partner.id}):
            source.write(link)
            with patch(REQUESTS_PATH, return_value=self._send_response()):
                message = self.env['connect.message'].send(
                    '+15550002222', 'Hi', res_id=source.id, res_model='connect.message')
            self.assertEqual((message.res_model, message.res_id), ('res.partner', partner.id))
        self.assertTrue(partner.message_ids.filtered(lambda m: 'Hi' in (m.body or '')))

    def test_send_needs_access_to_messages_and_the_record(self):
        portal = new_test_user(self.env, login='ib_portal', groups='base.group_portal')
        user = new_test_user(
            self.env, login='ib_sender', groups='base.group_user,connect.group_user')
        self.env['connect.user'].with_context(no_clear_cache=True).create({
            'user': user.id, 'message_provider': 'infobip',
            'infobip_outgoing_callerid': self.callerid.id})
        hidden = self.env['res.partner'].create({'name': 'Hidden'})
        self.env['ir.access'].create({
            'name': 'Hide one contact', 'operation': 'crud',
            'model_id': self.env.ref('base.model_res_partner').id,
            'domain': "[('id', '!=', %d)]" % hidden.id})
        Message = self.env['connect.message']
        settings = type(self.env['connect.settings'])
        with patch(REQUESTS_PATH, return_value=self._send_response()) as request:
            with patch.object(settings, '_get_message_provider', autospec=True,
                              return_value='infobip'), self.assertRaises(AccessError):
                Message.with_user(portal).send(
                    '+15550002222', 'Hi', outgoing_callerid='+15550001111')
            with self.assertRaises(AccessError):
                Message.with_user(user).send(
                    '+15550002222', 'Hi', res_id=hidden.id, res_model='res.partner')
            request.assert_not_called()
            self.assertTrue(Message.with_user(user).send('+15550002222', 'Hi'))
