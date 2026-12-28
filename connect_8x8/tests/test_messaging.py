# -*- coding: utf-8 -*-
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.tools import mute_logger

from odoo.addons.connect_8x8.models.settings import Settings
from odoo.addons.connect_8x8.models.utils import format_eightx8_debug_payload

from .common import EightX8TestCommon


@tagged('post_install', '-at_install')
class TestEightX8Messaging(EightX8TestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['connect.8x8.outgoing_callerid'].create({
            'number': '+15550001234', 'friendly_name': 'Default',
            'is_default': True})
        cls.number = cls.env['connect.8x8.number'].create({
            'phone_number': '+15550001234'})
        cls.sender = cls._create_phone_user(
            'eightx8_sms', message_provider='8x8')
        cls._grant_group(cls.sender.user, 'connect.group_user')
        cls.partner = cls.env['res.partner'].create({
            'name': 'Texter', 'phone': '+15550009999'})

    def _send(self, response, **kwargs):
        captured = {}

        def api(_self, method, path, payload=None, **kw):
            captured.update({'method': method, 'path': path, 'payload': payload})
            return response

        with patch.object(Settings, '_eightx8_sms_request', autospec=True,
                          side_effect=api):
            message = self.env['connect.message'].with_user(
                self.sender.user).send('+15550009999', 'Hello', **kwargs)
        return captured, message

    def test_retry_checks_original_provider_before_dispatch(self):
        message = self.env['connect.message'].sudo().create({
            'from_number': '+15550001111', 'to_number': '+15550002222',
            'status': 'failed', 'message_type': 'sms', 'body': 'Test',
            'sender_user': self.sender.user.id,
        }).with_user(self.sender.user)
        with patch.object(type(message), 'send') as send:
            with patch.object(type(message), '_check_retry_provider',
                              side_effect=ValidationError('Original provider')) as guard:
                with self.assertRaisesRegex(ValidationError, 'Original provider'):
                    message.action_retry()
                guard.assert_called_once_with('8x8')
                send.assert_not_called()
            with patch.object(type(self.env['connect.settings']), '_get_message_provider',
                              return_value='another-provider'):
                message.action_retry()
                send.assert_not_called()
            message.action_retry()
            send.assert_called_once_with(
                recipient='+15550002222', body='Test', res_id=None, res_model=None,
                outgoing_callerid='+15550001111')

    def test_send_posts_the_sms_and_logs_it(self):
        captured, message = self._send(
            {'umid': 'umid-1', 'status': {'code': 'QUEUED'}},
            res_model='res.partner', res_id=self.partner.id)
        self.assertEqual(captured['path'], 'messages')
        payload = captured['payload']
        self.assertEqual(payload['source'], '+15550001234')
        self.assertEqual(payload['destination'], '+15550009999')
        self.assertEqual(payload['text'], 'Hello')
        self.assertIn('token=test-webhook-token', payload['dlrCallbackUrl'])
        self.assertEqual(message.message_sid, 'umid-1')
        self.assertEqual(message.status, 'queued')
        self.assertEqual(message.direction, 'outgoing')
        self.assertEqual(message.partner, self.partner)

    def test_send_keeps_the_contact_written_to(self):
        other = self.partner.copy({'name': 'Same number', 'phone': '+15550009999'})
        for index, partner in enumerate((self.partner, other)):
            _captured, message = self._send(
                {'umid': 'umid-shared-{}'.format(index), 'status': {'code': 'QUEUED'}},
                res_model='res.partner', res_id=partner.id)
            self.assertEqual(message.partner, partner)

    def test_rejected_send_is_an_error(self):
        with self.assertRaises(ValidationError) as ctx:
            self._send({'umid': 'umid-2', 'status': {
                'code': 'REJECTED', 'description': 'bad sender'}})
        self.assertIn('bad sender', str(ctx.exception))
        self.assertFalse(self.env['connect.message'].sudo().search(
            [('message_sid', '=', 'umid-2')]))

    def test_address_ownership_survives_coinstallation(self):
        rows = self.env['connect.message']
        self.assertIn(self.number.phone_number, rows._owned_message_addresses())
        addresses = [self.number.phone_number]
        if 'connect.infobip.number' in self.env:
            other = self.env['connect.infobip.number'].with_context(skip_infobip_sync=True).create({
                'phone_number': '+15550005554', 'number_key': 'sms-owned', 'capabilities': 'SMS'})
            addresses.append(other.phone_number)
        batch = rows.create([{'status': 'sent', 'from_number': value, 'to_number': '+15550009999'}
                             for value in addresses])
        self.assertEqual(batch.mapped('direction'), ['outgoing'] * len(batch))
        batch[0].from_number = '+15550003333'
        self.assertEqual(batch[0].direction, 'incoming')
        batch.write({'status': 'received'})
        self.assertEqual(batch.mapped('direction'), ['incoming'] * len(batch))

    def test_default_sms_sender_is_used_without_a_callerid(self):
        self.env['connect.8x8.outgoing_callerid'].search([]).unlink()
        self.env['connect.settings'].sudo().set_param(
            'eightx8_sms_sender', 'ODOO')
        captured, message = self._send(
            {'umid': 'umid-s', 'status': {'code': 'QUEUED'}})
        self.assertEqual(captured['payload']['source'], 'ODOO')
        self.assertEqual(message.from_number, 'ODOO')
        composer = self.env['sms.composer'].with_user(self.sender.user)
        self.assertIn(('ODOO', 'ODOO'), composer._list_all_numbers())

    def test_composer_shows_one_active_sender_selector(self):
        wizard = self.env['sms.composer'].with_user(self.sender.user)
        initial = wizard.with_context(default_composition_mode='comment', default_res_model='res.partner')
        spec = {name: {} for name in ('composition_mode', 'res_model', 'eightx8_can_send_sms')}
        self.assertTrue(initial.onchange({}, [], spec)['value']['eightx8_can_send_sms'])
        with patch.object(type(self.env['connect.settings']), '_get_message_provider',
                          return_value='another-provider'):
            self.assertFalse(wizard.new({}).eightx8_can_send_sms)

    def test_composer_does_not_offer_8x8_for_another_provider(self):
        self.env['connect.settings'].sudo().set_param('eightx8_sms_sender', 'ODOO')
        composer = self.env['sms.composer'].with_user(self.sender.user)
        with patch.object(type(self.env['connect.settings']), '_get_message_provider',
                          return_value='another-provider'):
            choices = dict(composer._list_all_numbers())
        self.assertNotIn('ODOO', choices)
        self.assertNotIn(self.number.phone_number, choices)

    def test_inbound_message_creates_the_record_and_threads(self):
        Message = self._as_webhook('connect.message')
        event = {
            'namespace': 'SMS', 'eventType': 'inbound_message_received',
            'payload': {'umid': 'mo-1', 'source': '+15550009999',
                        'destination': '+15550001234', 'body': 'Hi back',
                        'timestamp': '2026-10-20T10:00:00Z'}}
        Message._eightx8_receive(event)
        message = self.env['connect.message'].sudo().search(
            [('message_sid', '=', 'mo-1')])
        self.assertEqual(len(message), 1)
        self.assertEqual(message.status, 'received')
        self.assertEqual(message.direction, 'incoming')
        self.assertEqual(message.partner, self.partner)
        self.assertEqual(message.res_model, 'res.partner')
        # A redelivery is ignored.
        Message._eightx8_receive(event)
        self.assertEqual(self.env['connect.message'].sudo().search_count(
            [('message_sid', '=', 'mo-1')]), 1)

    def test_delivery_receipt_updates_the_status(self):
        _captured, message = self._send(
            {'umid': 'umid-3', 'status': {'code': 'QUEUED'}})
        self._as_webhook('connect.message')._eightx8_receive({
            'eventType': 'outbound_message_status_changed',
            'payload': {'umid': 'umid-3', 'status': {
                'state': 'delivered', 'detail': 'delivered_to_recipient'}}})
        self.assertEqual(message.status, 'delivered')
        self._as_webhook('connect.message')._eightx8_receive({
            'eventType': 'outbound_message_status_changed',
            'payload': {'umid': 'umid-3', 'status': {
                'state': 'undelivered', 'errorCode': 15,
                'errorMessage': 'Invalid destination'}}})
        self.assertEqual(message.status, 'undelivered')
        self.assertTrue(message.has_error)
        self.assertEqual(message.error_code, '15')

    def test_late_receipt_does_not_undo_the_delivery(self):
        _captured, message = self._send(
            {'umid': 'umid-4', 'status': {'code': 'QUEUED'}})
        for state in ('delivered', 'sent'):
            self._as_webhook('connect.message')._eightx8_receive({
                'eventType': 'outbound_message_status_changed',
                'payload': {'umid': 'umid-4', 'status': {'state': state}}})
        self.assertEqual(message.status, 'delivered')

    def test_reply_to_a_message_without_a_document_reaches_the_contact(self):
        self._send({'umid': 'umid-5', 'status': {'code': 'QUEUED'}})
        self._as_webhook('connect.message')._eightx8_receive({
            'eventType': 'inbound_message_received',
            'payload': {'umid': 'mo-2', 'source': '+15550009999',
                        'destination': '+15550001234', 'body': 'Reply'}})
        message = self.env['connect.message'].sudo().search(
            [('message_sid', '=', 'mo-2')])
        self.assertEqual(
            (message.res_model, message.res_id), ('res.partner', self.partner.id))

    def _inbound(self, **payload):
        return {
            'eventType': 'inbound_message_received',
            'payload': dict({
                'source': '+15550009999', 'destination': '+15550001234',
                'body': 'Hi'}, **payload)}

    def test_sender_name_is_kept(self):
        self._as_webhook('connect.message')._eightx8_receive(
            self._inbound(umid='mo-name', source='MyBank'))
        message = self.env['connect.message'].sudo().search(
            [('message_sid', '=', 'mo-name')])
        self.assertEqual(message.from_number, 'MyBank')

    def test_failed_contact_does_not_lose_the_message(self):
        def fail(_self, *args, **kwargs):
            _self.env.cr.execute('SELECT 1/0')

        Partner = type(self.env['res.partner'])
        with patch.object(Partner, 'create_record_from_message', autospec=True,
                          side_effect=fail), mute_logger(
                'odoo.sql_db', 'odoo.addons.connect_8x8.models.message'):
            self._as_webhook('connect.message')._eightx8_receive(
                self._inbound(umid='mo-contact', source='+15550007777'))
        self.assertTrue(self.env['connect.message'].sudo().search(
            [('message_sid', '=', 'mo-contact')]))

    def test_failed_event_is_reported_to_8x8(self):
        # A 200 would tell 8x8 not to send the message again.
        Message = self.env['connect.message']
        with patch.object(type(Message), '_eightx8_receive_inbound',
                          autospec=True, side_effect=ValueError('broken')):
            with self.assertRaises(ValueError):
                self._as_webhook('connect.message')._eightx8_receive(
                    self._inbound(umid='mo-broken'))

    def test_successful_receipt_clears_the_error(self):
        _captured, message = self._send(
            {'umid': 'umid-6', 'status': {'code': 'QUEUED'}})
        for status in ({'state': 'undelivered', 'errorCode': 15},
                       {'state': 'delivered'}):
            self._as_webhook('connect.message')._eightx8_receive({
                'eventType': 'outbound_message_status_changed',
                'payload': {'umid': 'umid-6', 'status': status}})
        self.assertEqual(message.status, 'delivered')
        self.assertFalse(message.has_error)
        self.assertFalse(message.error_code)

    def test_composer_sends_to_a_typed_number(self):
        composer = self.env['sms.composer'].with_user(self.sender.user)
        Message = type(self.env['connect.message'])
        with patch.object(Message, 'send', autospec=True) as send:
            composer.create({
                'composition_mode': 'numbers', 'numbers': '+12025550123',
                'body': 'Hello'})._action_send_sms()
            self.assertEqual(send.call_args.args[1], '+12025550123')
            send.reset_mock()
            with self.assertRaises(UserError):
                composer.create({
                    'composition_mode': 'numbers', 'body': 'Hello',
                    'numbers': '+12025550123,+12025550124'})._action_send_sms()
            send.assert_not_called()

    def test_debug_log_hides_media_links(self):
        text = format_eightx8_debug_payload({
            'mediaUrls': ['https://media.example.test/a?signature=secret'],
            'externalFileUrl': 'https://bucket.example.test/b?signature=secret'})
        self.assertNotIn('secret', text)

    def test_failed_note_keeps_the_sent_message(self):
        def fail(_self, *args, **kwargs):
            _self.env.cr.execute('SELECT 1/0')

        with patch.object(type(self.partner), 'message_post', autospec=True,
                          side_effect=fail), mute_logger(
                'odoo.sql_db', 'odoo.addons.connect_8x8.models.message'):
            _captured, message = self._send(
                {'umid': 'umid-note', 'status': {'code': 'QUEUED'}},
                res_model='res.partner', res_id=self.partner.id)
        self.assertEqual(message.message_sid, 'umid-note')

    def test_send_needs_access_to_the_document(self):
        # Only administrators can read the message configuration.
        config = self.env['connect.8x8.message_configuration'].create({
            'number': self.number.id})
        with patch.object(Settings, '_eightx8_sms_request', autospec=True) as api:
            with self.assertRaises(AccessError):
                self.env['connect.message'].with_user(self.sender.user).send(
                    '+15550009999', 'Hello', res_model=config._name, res_id=config.id)
            failed = self.env['connect.message'].sudo().create({
                'from_number': '+15550001234', 'to_number': '+15550009999',
                'status': 'failed', 'body': 'Test', 'sender_user': self.sender.user.id,
                'res_model': config._name, 'res_id': config.id})
            with self.assertRaises(AccessError):
                failed.with_user(self.sender.user).action_retry()
        api.assert_not_called()

    def test_reply_belongs_to_the_contact_written_to(self):
        other = self.partner.copy({'name': 'Same number', 'phone': '+15550009999'})
        for index, partner in enumerate((self.partner, other)):
            _captured, sent = self._send(
                {'umid': 'umid-reply-{}'.format(index), 'status': {'code': 'QUEUED'}},
                res_model='res.partner', res_id=partner.id)
            self._as_webhook('connect.message')._eightx8_receive(
                self._inbound(umid='mo-reply-{}'.format(index)))
            message = self.env['connect.message'].sudo().search(
                [('message_sid', '=', 'mo-reply-{}'.format(index))])
            self.assertEqual(message.partner, partner)
            self.assertEqual(message.res_id, partner.id)
            chatter = partner.message_ids.filtered(
                lambda rec: rec.connect_message == message)
            self.assertEqual(chatter.author_id, partner)
            # Messages of one transaction share the creation time.
            sent.sudo().unlink()

    def test_only_connect_users_can_send(self):
        portal = new_test_user(
            self.env, login='eightx8_portal', groups='base.group_portal')
        employee = new_test_user(self.env, login='eightx8_no_role')
        with patch.object(Settings, '_eightx8_sms_request', autospec=True) as api, \
                patch.object(type(self.env['connect.settings']), '_get_message_provider', autospec=True,
                             return_value='8x8'):
            for user in (portal, employee):
                with self.assertRaises(AccessError):
                    self.env['connect.message'].with_user(user).send(
                        '+15550009999', 'Hello', outgoing_callerid='+15550001234')
        api.assert_not_called()

    def test_undelivered_message_can_be_retried_from_the_form(self):
        _captured, message = self._send(
            {'umid': 'umid-retry', 'status': {'code': 'QUEUED'}})
        message = message.with_user(self.sender.user)
        self.assertFalse(message.eightx8_can_retry)
        message.sudo().status = 'undelivered'
        self.assertTrue(message.eightx8_can_retry)
        # The core button already serves this status.
        message.sudo().status = 'failed'
        self.assertFalse(message.eightx8_can_retry)

    def test_sms_from_the_messages_list_continues_on_the_linked_record(self):
        source = self.env['connect.message'].sudo().create({
            'from_number': '+15550009999', 'to_number': '+15550001234',
            'status': 'received', 'message_type': 'sms', 'partner': self.partner.id})
        for index, link in enumerate((
                {}, {'res_model': 'res.partner', 'res_id': self.partner.id})):
            source.write(link)
            _captured, message = self._send(
                {'umid': 'umid-list-{}'.format(index), 'status': {'code': 'QUEUED'}},
                res_model='connect.message', res_id=source.id)
            self.assertEqual(
                (message.res_model, message.res_id), ('res.partner', self.partner.id))
            self.assertTrue(self.partner.message_ids.filtered(
                lambda note: 'id={}&'.format(message.id) in (note.body or '').replace('&amp;', '&')))

    def test_reply_to_a_message_linked_to_the_messages_list_reaches_the_contact(self):
        # Earlier versions linked such a message to the opened message.
        source = self.env['connect.message'].sudo().create({
            'from_number': '+15550009999', 'to_number': '+15550001234',
            'status': 'received', 'message_type': 'sms'})
        self.env['connect.message'].sudo().create({
            'from_number': '+15550001234', 'to_number': '+15550009999',
            'status': 'sent', 'message_type': 'sms', 'sender_user': self.sender.user.id,
            'res_model': 'connect.message', 'res_id': source.id})
        self._as_webhook('connect.message')._eightx8_receive(self._inbound(umid='mo-list'))
        message = self.env['connect.message'].sudo().search([('message_sid', '=', 'mo-list')])
        self.assertEqual(
            (message.res_model, message.res_id, message.partner),
            ('res.partner', self.partner.id, self.partner))
        self.assertTrue(self.partner.message_ids.filtered(
            lambda note: note.connect_message == message))
