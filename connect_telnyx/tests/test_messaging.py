# -*- coding: utf-8 -*-
from odoo.addons.connect.compat import has_access
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

from odoo import fields, release
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from odoo.addons.connect_telnyx.models.settings import Settings

from ..models.whatsapp_template import TEMPLATE_SYNC
from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestTelnyxMessaging(TelnyxTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].sudo()
        cls.settings.set_param('telnyx_auto_sync', False)
        # The sending user must resolve to the Telnyx messaging provider
        # even when another provider module is installed alongside.
        cls.sender = cls._create_connect_user(
            'telnyx_messaging', message_provider='telnyx')
        cls._grant_group(cls.sender.user, 'connect.group_admin')
        cls.env = cls.env(user=cls.sender.user)
        cls.callerid = cls.env['connect.telnyx.outgoing_callerid'].create({
            'number': '+15550005555',
            'friendly_name': 'Default sender',
            'is_default': True,
        })

    def test_sender_choices_follow_my_provider_and_recheck_archived_numbers(self):
        own = self.env['connect.telnyx.number'].sudo().create({'phone_number': '+12025550123'})
        wizard = self.env['sms.composer']
        choices = dict(wizard._list_all_numbers())
        self.assertIn(own.phone_number, choices)
        if 'connect.twilio.number' in self.env:
            peer = self.env['connect.twilio.number'].sudo().create({'phone_number': '+12025550124'})
            self.assertNotIn(peer.phone_number, dict(wizard._list_all_numbers()))
            self.assertIn(peer.phone_number, self.env['connect.message']._owned_message_addresses())
        self.assertIn(own.phone_number, self.env['connect.message']._owned_message_addresses())
        draft = wizard.create({'composition_mode': 'numbers', 'body': 'Check sender',
                               'outgoing_callerid': own.phone_number})
        own.active = False
        self.assertNotIn(own.phone_number, dict(wizard._list_all_numbers()))
        with patch.object(type(self.env['connect.message']), 'send') as send:
            with self.assertRaisesRegex(ValidationError, 'Select a sender'):
                draft.action_send_sms()
            send.assert_not_called()

    def test_keypad_uses_the_edited_number_with_telnyx_as_message_provider(self):
        wizard = self.env['sms.composer'].with_context(
            default_composition_mode='numbers', default_numbers='+12025550144',
        ).create({'body': 'From keypad'})
        self.assertTrue(wizard.recipient_single_valid)
        wizard.numbers = '+1 (202) 555-0145'
        with patch.object(type(self.env['connect.message']), 'send') as send:
            wizard.action_send_sms()
            send.assert_called_once()
            self.assertEqual(send.call_args.args[:2], ('+12025550145', wizard.body))
            send.reset_mock()
            for value in (False, '   ', '+12', 'invalid', '+12025550144,+12025550145',
                          '+12025550144,', '+12025550144 +12025550145', '+12025550144 ext 15'):
                wizard.numbers = value
                self.assertFalse(wizard.sanitized_numbers, value)
                self.assertFalse(wizard.recipient_single_valid)
                with self.assertRaises(UserError):
                    wizard.action_send_sms()
            send.assert_not_called()
            wizard.numbers = '+12025550146'
            self.assertTrue(wizard.recipient_single_valid)
            wizard.action_send_sms()
            send.assert_called_once()
            self.assertEqual(send.call_args.args[0], '+12025550146')

    def test_keypad_preserves_other_providers_number_list(self):
        numbers = '+12025550144,+12025550145'
        with patch.object(type(self.settings), '_get_message_provider', return_value='twilio'):
            wizard = self.env['sms.composer'].create({
                'composition_mode': 'numbers', 'numbers': numbers, 'body': 'Other provider'})
            self.assertFalse(wizard.telnyx_can_attach)
            self.assertEqual(wizard.sanitized_numbers, numbers)
            self.assertFalse(wizard.recipient_single_valid)

    def test_provider_change_cannot_submit_an_attachment_or_pool_draft_as_text(self):
        wizard = self.env['sms.composer'].create({'body': 'Sensitive draft', 'composition_mode': 'numbers'})
        pdf = self.env['ir.attachment'].sudo().create({
            'name': 'work.pdf', 'raw': b'%PDF-1.0', 'res_model': wizard._name, 'res_id': wizard.id})
        with patch.object(type(self.settings), '_get_message_provider', return_value='twilio'), patch.object(
                type(self.env['connect.message']), 'send') as send:
            for vals in ({'telnyx_pool': True}, {'telnyx_pool': False, 'telnyx_uploads': [(6, 0, pdf.ids)]}):
                wizard.sudo().write(vals)
                with self.assertRaisesRegex(UserError, 'requires Telnyx'):
                    wizard.action_send_sms()
            self.assertEqual(wizard.sudo().telnyx_uploads, pdf)
            send.assert_not_called()

    def test_receipt_restrictions_follow_the_message_across_provider_changes(self):
        messages = self.env['connect.message']
        for marker in ({'telnyx_masked': True}, {'telnyx_pooled': True},
                       {'telnyx_sms_profile_sid': 'test-profile'}, {'telnyx_mms_state': 'removed'}):
            receipt = messages.sudo().create(dict(marker, from_number='+12025550124',
                                                   to_number='+12025550128', status='failed', body='Test'))
            with self.assertRaises(ValidationError):
                receipt._check_retry_provider('twilio')
            if 'connect.twilio.number' in self.env:
                with patch.object(type(self.settings), '_get_message_provider', return_value='twilio'), patch.object(
                        type(messages), 'send') as send, self.assertRaises(ValidationError):
                    receipt.action_retry()
                send.assert_not_called()

    def test_select_provider_before_sending_and_ignore_non_failed_retries(self):
        partner = self.env['res.partner'].sudo().create({'name': 'Routing example', 'phone': '+12025550129'})
        receipt = self.env['connect.message'].sudo().create({
            'from_number': partner.phone, 'to_number': '+12025550130', 'status': 'received'})
        with patch.object(type(self.settings), '_get_message_provider', side_effect=UserError('Choose first.')):
            self.assertTrue(receipt.with_user(self.sender.user).action_retry())
            wizard = self.env['sms.composer'].create({
                'res_model': 'res.partner', 'res_id': partner.id, 'number_field_name': 'phone',
                'composition_mode': 'comment', 'body': 'Choose a provider'})
            self.assertIn('messaging provider', wizard.telnyx_text_warning)
            self.assertTrue(wizard.telnyx_text_blocked)
            self.assertFalse(wizard._list_all_numbers())
            with self.assertRaisesRegex(UserError, 'Choose first'):
                wizard.action_send_sms()

    def test_mixed_retry_batch_validates_all_rows_before_first_delivery(self):
        messages = self.env['connect.message'].sudo()
        vals = {'status': 'failed', 'message_type': 'sms', 'from_number': '+12025550125',
                'to_number': '+12025550126', 'body': 'Ordinary SMS'}
        batch = messages.create([vals, dict(vals, message_type='mms', num_media=1)])
        with patch.object(type(messages), 'send') as send:
            with self.assertRaisesRegex(ValidationError, 'original channel'):
                batch.with_user(self.sender.user).action_retry()
            send.assert_not_called()

    def test_repeated_inbound_event_routes_once_as_webhook_user(self):
        message = self.env['connect.message'].with_user(
            self.env.ref('connect.user_connect_webhook'))
        event = {'data': {'event_type': 'message.received', 'payload': {
            'id': 'telnyx-retry-message', 'text': 'New enquiry',
            'from': {'phone_number': '+15550008884'},
            'to': [{'phone_number': self.callerid.number}],
        }}}
        message._telnyx_receive(event)
        message._telnyx_receive(event)
        saved = message.sudo().search([('message_sid', '=', 'telnyx-retry-message')])
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved.res_model, 'res.partner')
        self.assertTrue(saved.res_id)
        self.assertEqual(saved.partner.id, saved.res_id)
        self.assertEqual(saved.partner.connect_messages_count, 1)
        self.assertEqual(saved.telnyx_received_id, 'telnyx-retry-message')

    def test_database_error_during_contact_creation_keeps_the_inbound_message(self):
        message = self.env['connect.message'].with_user(self.env.ref('connect.user_connect_webhook'))

        def fail(records, *args, **kwargs):
            records.env.cr.execute('SELECT 1 / 0', log_exceptions=False)

        with patch.object(type(self.env['res.partner']), 'create_record_from_message', autospec=True,
                          side_effect=fail):
            message._telnyx_receive({'data': {'event_type': 'message.received', 'payload': {
                'id': 'contact-database-error', 'text': 'New enquiry', 'from': {'phone_number': '+15550008885'},
                'to': [{'phone_number': self.callerid.number}]}}})
        saved = message.sudo().search([('message_sid', '=', 'contact-database-error')])
        self.assertEqual((len(saved), saved.body, saved.res_id), (1, 'New enquiry', 0))

    def test_database_error_in_chatter_keeps_the_inbound_message(self):
        partner = self.env['res.partner'].sudo().create({'name': 'Inbound chatter', 'phone': '+12025550128'})
        message = self.env['connect.message'].with_user(self.env.ref('connect.user_connect_webhook'))

        def fail(records, **kwargs):
            records.env.cr.execute('SELECT 1 / 0', log_exceptions=False)

        with patch.object(type(partner), 'message_post', autospec=True, side_effect=fail):
            message._telnyx_receive({'data': {'event_type': 'message.received', 'payload': {
                'id': 'inbound-chatter-error', 'text': 'Hello', 'from': {'phone_number': partner.phone},
                'to': [{'phone_number': self.callerid.number}]}}})
        saved = message.sudo().search([('message_sid', '=', 'inbound-chatter-error')])
        self.assertEqual((len(saved), saved.partner, saved.res_id), (1, partner, partner.id))

    def test_database_error_in_chatter_keeps_the_accepted_sms(self):
        self._grant_group(self.sender.user, 'base.group_partner_manager')
        partner = self.env['res.partner'].sudo().create({'name': 'Chatter error', 'phone': '+12025550129'})

        def fail(records, **kwargs):
            records.env.cr.execute('SELECT 1 / 0', log_exceptions=False)

        messages = self.env['connect.message']
        with patch.object(type(messages), 'telnyx_client_send', return_value=SimpleNamespace(
                id='accepted-before-chatter', errors=[], media=[])), patch.object(
                    type(partner), 'message_post', autospec=True, side_effect=fail):
            messages.send(partner.phone, 'Hello', res_id=partner.id, res_model=partner._name)
        saved = messages.sudo().search([('message_sid', '=', 'accepted-before-chatter')])
        self.assertEqual((len(saved), saved.res_id), (1, partner.id))

    def test_receipt_key_survives_two_workers_that_both_miss_the_initial_search(self):
        messages = self.env['connect.message'].sudo()
        values = {'message_sid': 'simultaneous-text', 'message_type': 'sms', 'status': 'received',
                  'from_number': '+12025550129', 'to_number': self.callerid.number, 'body': 'First message'}
        first = messages._create_telnyx_inbound(values)
        self.assertTrue(first)
        second = messages._create_telnyx_inbound(dict(values, body='Replayed message'))
        self.assertFalse(second)
        self.assertEqual(messages.search([('message_sid', '=', values['message_sid'])]), first)
        self.assertEqual(first.body, 'First message')
        self.assertEqual(first.telnyx_received_id, values['message_sid'])
        with self.assertRaises(AccessError):
            first.with_user(self.sender.user).write({'telnyx_received_id': False})
        with self.assertRaises(AccessError):
            messages.with_user(self.sender.user).with_context(
                default_telnyx_received_id='spoofed').create(dict(values, message_sid='fake'))

    def test_unrelated_records_remain_unconstrained_and_rollback_releases_the_key(self):
        messages = self.env['connect.message'].sudo()
        values = {'message_sid': 'unrelated', 'status': 'received', 'message_type': 'sms',
                  'from_number': '+12025550129', 'to_number': self.callerid.number}
        existing = messages.create([values.copy(), values.copy()])
        self.assertEqual(len(existing), 2)
        self.assertFalse(any(existing.mapped('telnyx_received_id')))
        values['message_sid'] = 'retry-after-error'
        with self.assertRaisesRegex(ValueError, 'later step'), self.env.cr.savepoint():
            self.assertTrue(messages._create_telnyx_inbound(values))
            raise ValueError('later step')
        saved = messages._create_telnyx_inbound(values)
        self.assertEqual(saved.telnyx_received_id, 'retry-after-error')

    def test_incomplete_inbound_envelopes_never_route_a_customer_record(self):
        messages = self.env['connect.message'].with_user(self.env.ref('connect.user_connect_webhook'))
        base = {'id': 'wrong-direction', 'from': {'phone_number': '+12025550129'},
                'to': [{'phone_number': self.callerid.number}], 'type': 'SMS'}
        with patch.object(
                type(self.env['res.partner']), 'get_partner_by_number') as lookup:
            for change in ({'id': False}, {'id': ' '}, {'id': 'x' * 256}, {'id': 'bad\x00id'},
                           {'direction': 'outbound'}, {'record_type': 'event'}, {'from': {}}, {'to': []},
                           {'to': base['to'] + [{'phone_number': '+12025550130'}]}):
                messages._telnyx_receive({'data': {'event_type': 'message.received', 'payload': dict(base, **change)}})
            lookup.assert_not_called()

    def test_sms_reply_uses_last_successful_text_thread(self):
        messages = self.env['connect.message'].sudo()
        customer = '+12025550129'
        first, current = self.env['res.partner'].sudo().create([{'name': 'First'}, {'name': 'Current'}])
        values = {'from_number': self.callerid.number, 'to_number': customer, 'status': 'sent',
                  'sender_user': self.sender.user.id, 'message_type': 'sms', 'res_model': 'res.partner',
                  'res_id': first.id}
        messages.create([values.copy(), dict(values, message_type='mms', res_id=current.id),
                         dict(values, status='failed'), dict(values, message_type='WhatsApp'),
                         dict(values, status='queued'), dict(values, status='deferred'),
                         dict(values, status='unconfirmed', message_type='mms'),
                         dict(values, status='sending'), dict(values, has_error=True)])
        messages.with_user(self.env.ref('connect.user_connect_webhook'))._telnyx_receive({'data': {
            'event_type': 'message.received', 'payload': {
                'id': 'text-thread', 'type': 'SMS', 'text': 'Reply',
                'from': {'phone_number': customer}, 'to': {'phone_number': self.callerid.number}}}})
        reply = messages.search([('message_sid', '=', 'text-thread')])
        self.assertEqual((reply.res_model, reply.res_id), ('res.partner', current.id))

    def test_keypad_message_starts_a_new_thread_after_a_document_send(self):
        messages = self.env['connect.message'].sudo()
        customer, former = self.env['res.partner'].sudo().create([
            {'name': 'Customer', 'phone': '+12025550129'}, {'name': 'Former document'}])
        outbound = {'from_number': self.callerid.number, 'to_number': customer.phone, 'status': 'sent',
                    'sender_user': self.sender.user.id, 'message_type': 'sms'}
        messages.create([dict(outbound, res_model=former._name, res_id=former.id), outbound])
        messages.with_user(self.env.ref('connect.user_connect_webhook'))._telnyx_receive({'data': {
            'event_type': 'message.received', 'payload': {
                'id': 'keypad-reply', 'type': 'SMS', 'text': 'New enquiry',
                'from': {'phone_number': customer.phone}, 'to': {'phone_number': self.callerid.number}}}})
        reply = messages.search([('message_sid', '=', 'keypad-reply')]).ensure_one()
        self.assertEqual((reply.res_model, reply.res_id), (customer._name, customer.id))
        post = self.env['mail.message'].sudo().search([('connect_message', '=', reply.id)]).ensure_one()
        self.assertEqual((post.model, post.res_id), (customer._name, customer.id))

        if release.version_info[0] >= 19:
            from odoo.addons.mail.tools.discuss import Store
            note = customer.message_post(body='Internal note', message_type='comment')
            items = Store().add(post | note).get_result()['mail.message']
            self.assertEqual({item['id']: item['telnyx_can_reply'] for item in items if item['id'] in (post | note).ids},
                             {post.id: True, note.id: False})

    def test_unidentified_sms_cannot_route_a_reply_to_an_old_document(self):
        messages = self.env['connect.message'].sudo()
        customer, old = self.env['res.partner'].sudo().create([
            {'name': 'Current', 'phone': '+12025550129'}, {'name': 'Previous'}])
        values = {'from_number': self.callerid.number, 'to_number': customer.phone, 'status': 'sent',
                  'sender_user': self.sender.user.id, 'message_type': 'sms', 'res_model': old._name, 'res_id': old.id}
        for sid in ('vonage-uuid', '8x8-umid'):
            messages.create(dict(values, message_sid=sid))
            messages.with_user(self.env.ref('connect.user_connect_webhook'))._telnyx_receive({'data': {
                'event_type': 'message.received', 'payload': {
                    'id': 'reply-' + sid, 'type': 'SMS', 'text': 'New enquiry',
                    'from': {'phone_number': customer.phone}, 'to': {'phone_number': self.callerid.number}}}})
            reply = messages.search([('message_sid', '=', 'reply-' + sid)]).ensure_one()
            self.assertEqual((reply.res_model, reply.res_id), (customer._name, customer.id))
            self.assertFalse(old.message_ids.filtered(lambda note: note.connect_message == reply))

    def test_profileless_reply_after_number_port_skips_twilio_document(self):
        messages = self.env['connect.message'].sudo()
        if 'account_sid' not in messages._fields:
            self.skipTest('Requires connect_twilio')
        customer = self.env['res.partner'].sudo().create({'name': 'Customer', 'phone': '+12025550129'})
        former = self.env['res.partner'].sudo().create({'name': 'Former document'})
        messages.create({
            'from_number': self.callerid.number, 'to_number': customer.phone, 'status': 'delivered',
            'sender_user': self.sender.user.id, 'message_type': 'sms', 'res_model': former._name,
            'res_id': former.id, 'account_sid': 'AC' + '1' * 32, 'message_sid': 'SM' + '2' * 32,
        })
        messages.with_user(self.env.ref('connect.user_connect_webhook'))._telnyx_receive({'data': {
            'event_type': 'message.received', 'payload': {
                'id': 'after-port', 'type': 'SMS', 'text': 'New enquiry',
                'from': {'phone_number': customer.phone}, 'to': {'phone_number': self.callerid.number}}}})
        reply = messages.search([('message_sid', '=', 'after-port')]).ensure_one()
        self.assertEqual((reply.res_model, reply.res_id), (customer._name, customer.id))

    def test_profileless_reply_skips_other_identifiable_providers(self):
        messages = self.env['connect.message'].sudo()
        markers = [key for key in ('voicetel_account_sid', 'bird_message_id', 'infobip_bulk_id')
                   if key in messages._fields]
        if not markers:
            self.skipTest('Requires VoiceTel, Bird or Infobip')
        current, former = self.env['res.partner'].sudo().create([{'name': 'Current'}, {'name': 'Former'}])
        values = {'from_number': self.callerid.number, 'to_number': '+12025550129', 'status': 'sent',
                  'sender_user': self.sender.user.id, 'message_type': 'sms', 'res_model': 'res.partner'}
        messages.create(dict(values, res_id=current.id, message_sid='legacy-telnyx', telnyx_sms_profile_sid='old'))
        for marker in markers:
            messages.create({**values, 'res_id': former.id, marker: 'former-provider',
                             'message_sid': False if marker == 'bird_message_id' else 'foreign-' + marker})
            sid = 'reply-' + marker
            messages.with_user(self.env.ref('connect.user_connect_webhook'))._telnyx_receive({'data': {
                'event_type': 'message.received', 'payload': {
                    'id': sid, 'type': 'SMS', 'text': 'New enquiry',
                    'from': {'phone_number': values['to_number']}, 'to': {'phone_number': self.callerid.number}}}})
            reply = messages.search([('message_sid', '=', sid)]).ensure_one()
            self.assertEqual((reply.res_model, reply.res_id), (current._name, current.id), marker)

    def test_expired_infobip_sms_stops_telnyx_retry_before_first_send(self):
        messages = self.env['connect.message']
        if 'infobip_bulk_id' not in messages._fields:
            self.skipTest('Requires connect_infobip')
        batch = self._failed_sms_batch()[:2]
        batch[1].sudo().write({'status': 'expired', 'infobip_bulk_id': 'bulk-1', 'message_sid': 'foreign-sms'})
        with patch.object(type(messages), 'send') as send:
            with self.assertRaisesRegex(ValidationError, 'original messaging provider'):
                batch.action_retry()
            send.assert_not_called()

    def test_reply_survives_uninstalled_document_model(self):
        messages = self.env['connect.message'].sudo()
        customer = '+12025550129'
        messages.create({'from_number': self.callerid.number, 'to_number': customer, 'status': 'sent',
                         'sender_user': self.sender.user.id, 'message_type': 'sms',
                         'res_model': 'removed.business.document', 'res_id': 123})
        messages.with_user(self.env.ref('connect.user_connect_webhook'))._telnyx_receive({'data': {
            'event_type': 'message.received', 'payload': {
                'id': 'removed-model-reply', 'type': 'SMS', 'text': 'Still here',
                'from': {'phone_number': customer}, 'to': {'phone_number': self.callerid.number}}}})
        reply = messages.search([('message_sid', '=', 'removed-model-reply')]).ensure_one()
        self.assertEqual((reply.body, reply.res_model), ('Still here', 'res.partner'))
        self.assertTrue(reply.res_id)

    def test_reply_uses_the_matching_profile_when_addresses_are_reused(self):
        messages = self.env['connect.message'].sudo()
        first, other = self.env['res.partner'].sudo().create([{'name': 'First'}, {'name': 'Other'}])
        vals = {'from_number': self.callerid.number, 'to_number': '+12025550129', 'status': 'sent',
                'sender_user': self.sender.user.id, 'message_type': 'sms', 'res_model': 'res.partner'}
        messages.create([dict(vals, res_id=first.id, telnyx_sms_profile_sid='original'),
                         dict(vals, res_id=other.id, telnyx_sms_profile_sid='new'),
                         dict(vals, res_id=other.id)])
        messages.with_user(self.env.ref('connect.user_connect_webhook'))._telnyx_receive({'data': {
            'event_type': 'message.received', 'payload': {
                'id': 'profile-thread', 'type': 'SMS', 'text': 'Reply', 'messaging_profile_id': 'original',
                'from': {'phone_number': vals['to_number']}, 'to': {'phone_number': self.callerid.number}}}})
        reply = messages.search([('message_sid', '=', 'profile-thread')])
        self.assertEqual((reply.res_model, reply.res_id), ('res.partner', first.id))

    def test_sdk_sms_checks_destination_and_keeps_queue_status_until_finalized(self):
        from telnyx.types.outbound_message_payload import OutboundMessagePayload

        self.settings.set_param('telnyx_messaging_profile_id', 'ordinary')
        messages = self.env['connect.message']
        phone = '+12025550137'
        data = {'id': 'sdk-msg', 'from': {'phone_number': self.callerid.number},
                'to': [{'phone_number': phone, 'status': 'queued'}], 'type': 'SMS'}
        with patch.object(Settings, 'get_telnyx_client') as api:
            response = api.return_value.with_options.return_value.messages.send.return_value
            for change in ({'from': {'phone_number': phone}}, {'messaging_profile_id': 'other'},
                           {'to': [{'phone_number': self.callerid.number}]},
                           {'to': [{'phone_number': phone, 'status': 'sending_failed'}]},
                           {'errors': [{'code': '40300', 'title': 'Recipient opted out'}]}):
                response.data = OutboundMessagePayload(**dict(data, **change))
                with self.assertRaises(ValidationError):
                    messages.send(phone, 'Test', outgoing_callerid=self.callerid.number)
            response.data = OutboundMessagePayload(**data)
            messages.send(phone, 'Test', outgoing_callerid=self.callerid.number)
        row = messages.sudo().search([('message_sid', '=', 'sdk-msg')])
        self.assertEqual((row.status, row.telnyx_sms_profile_sid), ('queued', 'ordinary'))
        target = {'phone_number': phone, 'status': 'delivered', 'errors': [{'code': '40010'}]}
        event = {'data': {'event_type': 'message.finalized', 'payload': dict(data, to=[target])}}
        messages._telnyx_receive(event)
        self.assertEqual(row.status, 'queued')
        target['status'] = 'expired'
        messages._telnyx_receive(event)
        self.assertEqual((row.status, row.error_code, row.has_error), ('failed', '40010', True))

    def test_sms_composer_and_retry_submit_the_checked_profile_and_selected_number(self):
        import json
        import httpx
        from telnyx import Telnyx

        self.settings.set_param('telnyx_messaging_profile_id', 'ordinary')
        line = self.env['connect.telnyx.number'].sudo().create({'phone_number': '+12025550123'})
        phone = '+12025550137'
        wizard = self.env['sms.composer'].create({
            'composition_mode': 'numbers', 'numbers': phone, 'body': 'Test', 'outgoing_callerid': line.phone_number})
        requests = []

        def accept(request):
            requests.append(json.loads(request.content))
            return httpx.Response(200, json={'data': {
                'id': 'checked-route-%d' % len(requests), 'messaging_profile_id': 'ordinary',
                'from': {'phone_number': line.phone_number}, 'to': [{'phone_number': phone, 'status': 'queued'}]}})

        with httpx.Client(transport=httpx.MockTransport(accept)) as http:
            client = Telnyx(api_key='test-key', http_client=http)
            with patch.object(Settings, 'get_telnyx_client', return_value=client):
                wizard.action_send_sms()
                messages = self.env['connect.message']
                messages._telnyx_receive({'data': {'event_type': 'message.finalized', 'payload': {
                    'id': 'checked-route-1', 'to': [{'phone_number': phone, 'status': 'delivery_failed'}]}}})
                messages.search([('message_sid', '=', 'checked-route-1')]).ensure_one().action_retry()
        expected = {'to': phone, 'from': line.phone_number, 'messaging_profile_id': 'ordinary', 'text': 'Test'}
        self.assertEqual(requests, [expected, expected])

    def test_sdk_does_not_repeat_sms_after_lost_response(self):
        import httpx
        from telnyx import Telnyx

        requests = []

        def lost_response(request):
            requests.append(request)
            raise httpx.ReadTimeout('Lost response', request=request)

        with httpx.Client(transport=httpx.MockTransport(lost_response)) as http:
            client = Telnyx(api_key='test-key', http_client=http)
            with patch.object(Settings, 'get_telnyx_client', return_value=client):
                with self.assertRaises(ValidationError):
                    self.env['connect.message'].send('+12025550137', 'Test', outgoing_callerid=self.callerid.number)
        self.assertEqual([request.method for request in requests], ['POST'])

    def test_sdk_delivery_unconfirmed_keeps_the_receipt_for_later_delivery(self):
        from telnyx.types.outbound_message_payload import OutboundMessagePayload

        phone = '+12025550137'
        target = {'phone_number': phone, 'status': 'delivery_unconfirmed'}
        messages = self.env['connect.message']
        with patch.object(Settings, 'get_telnyx_client') as api:
            api.return_value.with_options.return_value.messages.send.return_value.data = OutboundMessagePayload(
                id='sdk-unconfirmed', to=[target], type='SMS')
            messages.send(phone, 'Test', outgoing_callerid=self.callerid.number)
        row = messages.sudo().search([('message_sid', '=', 'sdk-unconfirmed')]).ensure_one()
        self.assertEqual(row.status, 'delivery_unconfirmed')
        messages._telnyx_receive({'data': {'event_type': 'message.finalized', 'payload': {
            'id': row.message_sid, 'to': [dict(target, status='delivered')]}}})
        self.assertEqual(row.status, 'delivered')

    def test_retry_batch_rechecks_original_profile_and_sender_before_sending(self):
        self.settings.set_param('telnyx_messaging_profile_id', 'new')
        messages = self.env['connect.message'].sudo()
        vals = {'status': 'failed', 'message_type': 'sms', 'from_number': self.callerid.number,
                'to_number': '+12025550126', 'body': 'Ordinary SMS'}
        allowed = messages.create(vals)
        with patch.object(type(messages), 'send') as send:
            for change in ({'telnyx_sms_profile_sid': 'old'}, {'from_number': 'obsolete'},
                           {'media_url': 'https://example.test/file'}):
                batch = allowed | messages.create(dict(vals, **change))
                with self.assertRaises(ValidationError):
                    batch.with_user(self.sender.user).action_retry()
            send.assert_not_called()

    def test_archived_sms_sender_blocks_default_and_whole_retry_batch(self):
        messages = self.env['connect.message']
        line = self.env['connect.telnyx.number'].sudo().create({'phone_number': self.callerid.number})
        batch = self._failed_sms_batch()[:2]
        batch[0].sudo().write({'from_number': '+12025550129'})
        line.active = False
        with patch.object(Settings, 'get_telnyx_client') as api:
            with self.assertRaisesRegex(ValidationError, 'active Telnyx number'):
                batch.action_retry()
            with self.assertRaisesRegex(ValidationError, 'active Telnyx number'):
                messages.send(batch[1].to_number, 'Default sender')
            api.assert_not_called()
        line.active = True
        with patch.object(type(messages), 'send') as send:
            batch.action_retry()
            self.assertEqual(send.call_count, 2)

    def _failed_sms_batch(self):
        return self.env['connect.message'].sudo().create([{
            'message_type': 'sms', 'status': 'failed', 'from_number': self.callerid.number,
            'to_number': phone, 'body': 'Private text',
        } for phone in ('+12025550126', '+12025550127', '+12025550128')]).with_user(self.sender.user)

    def test_retry_stops_on_later_user_error_and_keeps_first_receipt(self):
        batch = self._failed_sms_batch()
        first, second, third = batch

        def submit(recipient, sender, body):
            if recipient == first.to_number:
                return Mock(id='retry-first', media=[])
            # A local write from the failed attempt must roll back independently.
            second.sudo().write({'error_message': 'Partial update'})
            raise UserError(f'Carrier error for {recipient}: {body}')

        with patch.object(type(batch), 'telnyx_client_send', side_effect=submit) as send:
            action = batch.action_retry()
        self.assertEqual([call.args[0] for call in send.call_args_list], [first.to_number, second.to_number])
        receipt = batch.sudo().search([('message_sid', '=', 'retry-first')]).ensure_one()
        self.assertEqual((receipt.to_number, receipt.status), (first.to_number, 'sent'))
        self.assertFalse(second.error_message)
        self.assertEqual((action['type'], action['tag']), ('ir.actions.client', 'display_notification'))
        params = action['params']
        self.assertEqual((params['type'], params['sticky']), ('warning', True))
        for expected in ('submitted 1 SMS', f'#{second.id}', 'Telnyx', 'No remaining messages were sent'):
            self.assertIn(expected, params['message'])
        for private in (first.to_number, second.to_number, third.to_number, first.from_number, first.body):
            self.assertNotIn(private, str(action))

    def test_retry_first_error_propagates_and_full_success_returns_true(self):
        batch = self._failed_sms_batch()
        with patch.object(type(batch), 'telnyx_client_send', side_effect=ValidationError('Rejected')):
            with self.assertRaisesRegex(ValidationError, 'Rejected'):
                batch[0].action_retry()
        responses = [Mock(id=f'retry-ok-{row.id}', media=[]) for row in batch]
        with patch.object(type(batch), 'telnyx_client_send', side_effect=responses):
            self.assertIs(batch.action_retry(), True)
        receipts = batch.sudo().search([('message_sid', 'in', [item.id for item in responses])], order='id')
        self.assertEqual(receipts.mapped('to_number'), batch.mapped('to_number'))

    def test_retry_does_not_hide_unexpected_or_database_errors(self):
        from psycopg2 import OperationalError

        for error in (RuntimeError('Unexpected'), OperationalError('Database error')):
            batch = self._failed_sms_batch()
            with patch.object(Settings, 'get_telnyx_client') as api:
                send = api.return_value.with_options.return_value.messages.send
                send.side_effect = [Mock(data=Mock(id=f'retry-before-error-{batch[0].id}', media=[])), error]
                with self.assertRaises(type(error)):
                    batch.action_retry()
                self.assertEqual(send.call_count, 2)

    def test_future_start_does_not_override_stop(self):
        from .common import receive_subscription

        self.settings.set_param('telnyx_messaging_profile_id', 'sms-default')
        receive_subscription(self.env)
        receive_subscription(self.env, keyword='START', sid='future-start', time='2099-01-01T00:00:00Z')
        with self.assertRaisesRegex(ValidationError, 'opted out'):
            self.env['connect.telnyx.sms.consent']._check_send('+12025550137', self.callerid.number)

    def test_delivery_failure_exposes_sms_retry(self):
        message = self.env['connect.message'].sudo().create({
            'message_sid': 'telnyx-failed-message', 'message_type': 'sms',
            'from_number': self.callerid.number, 'to_number': '+15550008888',
        })
        message._telnyx_receive({'data': {
            'event_type': 'message.finalized',
            'payload': {'id': message.message_sid,
                        'to': [{'status': 'delivery_failed'}]},
        }})
        self.assertEqual(message.status, 'failed')
        self.assertTrue(message.has_error)

    def test_send_falls_back_to_the_default_caller_id(self):
        captured = {}

        def client_send(_self, recipient, sender, body):
            captured['sender'] = sender
            return type('Msg', (), {'id': 'msg-1', 'errors': [], 'media': []})()

        with patch.object(
                type(self.env['connect.message']), 'telnyx_client_send',
                autospec=True, side_effect=client_send):
            self.env['connect.message'].send('+15550006666', 'Hello')
        self.assertEqual(captured['sender'], self.callerid.number)

    def test_send_surfaces_the_provider_error(self):
        from telnyx import TelnyxError

        error = TelnyxError(
            "Error code: 400 - {'errors': [{'code': '40305', 'title': "
            "\"Invalid 'from' address\"}]}")

        class Messages:
            @staticmethod
            def send(**kwargs):
                raise error

        class Client:
            messages = Messages()

            def with_options(self, **kwargs):
                return self

        with patch.object(Settings, 'get_telnyx_client', autospec=True,
                          return_value=Client()):
            with self.assertRaises(ValidationError) as cm:
                self.env['connect.message'].send('+15550006666', 'Hello')
        self.assertIn("Invalid 'from' address", str(cm.exception))

    def test_whatsapp_endpoints_are_not_double_prefixed(self):
        """The SDK WhatsApp resources prefix their paths with /v2 while the
        client base URL already ends in /v2, so those calls go through the
        settings helper with a plain relative path."""
        calls = []

        def api_response(_self, method, path, **kwargs):
            calls.append(path)
            return {'data': [], 'meta': {'page_number': 1, 'total_pages': 0, 'total_results': 0}}

        with patch.object(Settings, '_telnyx_api_request', autospec=True,
                          side_effect=api_response):
            self.env['connect.telnyx.whatsapp_sender'].sync()
            self.env['connect.telnyx.whatsapp_template'].sync()
        self.assertEqual(
            calls, ['whatsapp/phone_numbers', 'whatsapp/message_templates'])
        for path in calls:
            self.assertFalse(path.startswith('/v2'))
            self.assertNotIn('v2/v2', path)

    def test_whatsapp_send_uses_an_existing_sdk_method(self):
        from telnyx import Telnyx
        client = Telnyx(api_key='test-key')
        self.assertTrue(
            hasattr(client.messages, 'whatsapp'),
            'The Telnyx SDK no longer exposes messages.whatsapp')

    def test_subscription_scope_sender_switch_and_retry(self):
        from .common import receive_subscription

        self.settings.set_param('telnyx_messaging_profile_id', 'sms-default')
        self.assertTrue(receive_subscription(self.env, keyword='  Stop all '))
        messages = self.env['connect.message']
        consent = self.env['connect.telnyx.sms.consent']
        with patch.object(Settings, 'get_telnyx_client') as api:
            with self.assertRaisesRegex(ValidationError, 'opted out'):
                messages.send('+12025550137', 'Hi', outgoing_callerid=self.callerid.number)
            failed = messages.sudo().create({
                'message_sid': 'sms-retry', 'message_type': 'sms', 'status': 'failed',
                'from_number': self.callerid.number, 'to_number': '+12025550137',
            })
            with self.assertRaisesRegex(ValidationError, 'opted out'):
                failed.with_user(self.sender.user).action_retry()
            allowed = messages.sudo().create({
                'message_sid': 'sms-allowed', 'message_type': 'sms', 'status': 'failed',
                'from_number': self.callerid.number, 'to_number': '+12025550138',
            })
            with self.assertRaisesRegex(ValidationError, 'opted out'):
                (allowed | failed).with_user(self.sender.user).action_retry()
            api.assert_not_called()
        self.assertTrue(consent._check_send('+12025550137', self.callerid.number, 'different-profile'))
        self.assertTrue(consent._check_send('+12025550138', self.callerid.number))

    def test_delayed_stop_withdraws_only_the_scheduled_profile_after_switch(self):
        from datetime import timedelta
        from odoo import fields
        from .common import receive_subscription

        self.settings.set_param('telnyx_messaging_profile_id', 'before-switch')
        assistant = self.env['connect.telnyx.ai_assistant'].sudo().with_context(skip_telnyx_ai_sync=True).create({
            'name': 'Reminder', 'instructions': 'Confirm the appointment.', 'sid': 'reminder-assistant'})
        events = self.env['connect.telnyx.scheduled_call'].sudo()
        values = {'name': 'Reminder', 'user_id': self.sender.user.id, 'assistant_id': assistant.id,
                  'caller_id': self.callerid.id, 'channel': 'sms_chat', 'text': 'Appointment',
                  'to_number': '+12025550137', 'permission_confirmed': True,
                  'scheduled_at': fields.Datetime.now() + timedelta(days=2)}
        old, current = events.create([values.copy(), values.copy()])
        with patch.object(type(self.settings), '_telnyx_check_binding', return_value=True), patch.object(
                type(events), '_budget_reservation', return_value={'budget_month': False, 'budget_amount': 0.0}):
            old.action_submit()
            self.settings.set_param('telnyx_messaging_profile_id', 'after-switch')
            current.action_submit()
        self.assertTrue(receive_subscription(self.env, profile='before-switch'))
        self.assertTrue(old.sms_revoked)
        self.assertFalse(old.permission_confirmed)
        self.assertFalse(current.sms_revoked)
        self.assertTrue(current.permission_confirmed)
        receive_subscription(self.env, profile='before-switch', keyword='START', sid='late-restart',
                             time='2026-03-04T10:01:03Z')
        self.assertTrue(self.env['connect.telnyx.sms.consent']._latest(old.to_number, 'before-switch').blocked)

    def test_racing_subscription_retries_have_one_effect_and_no_failed_insert_log(self):
        from .common import receive_subscription

        self.settings.set_param('telnyx_messaging_profile_id', 'sms-default')
        log = self.env['connect.telnyx.sms.consent'].sudo()
        with patch.object(type(log), '_stop_sending') as withdraw, patch.object(
                type(log), 'search_count', return_value=0), self.assertNoLogs('odoo.sql_db', level='ERROR'):
            for _i in range(2):
                self.assertTrue(receive_subscription(self.env, sid='concurrent-stop'))
            withdraw.assert_called_once()
        rows = log.search([('message_sid', '=', 'concurrent-stop')])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows.source, 'message')
        self.assertTrue(rows.blocked)
        self.assertFalse(log.search_count([('message_sid', '=like', 'pending:%')]))

    def test_outbound_or_non_message_envelopes_cannot_resubscribe_a_customer(self):
        from .common import receive_subscription, subscription
        from ..models.queue_agent import SIGNED_DOMAIN

        self.settings.set_param('telnyx_messaging_profile_id', 'sms-default')
        receive_subscription(self.env)
        webhook = self.env['connect.telnyx.sms.consent'].with_user(
            self.env.ref('connect.user_connect_webhook')).with_context(telnyx_signed_domain=SIGNED_DOMAIN)
        for change in ({'direction': 'outbound'}, {'record_type': 'event'}):
            event = subscription('START', sid='not-an-opt-in', time='2026-03-04T10:02:02Z')
            event['payload'].update(change)
            self.assertTrue(webhook._receive(event))
        self.assertFalse(webhook.sudo().search_count([('message_sid', '=', 'not-an-opt-in')]))
        self.assertTrue(webhook._latest('+12025550137', 'sms-default').blocked)

    def test_subscription_history_is_private_and_cannot_be_forged(self):
        from .common import receive_subscription, subscription

        self.settings.set_param('telnyx_messaging_profile_id', 'sms-default')
        log = self.env['connect.telnyx.sms.consent']
        self.assertFalse(log._receive(subscription('please stop')))
        self.assertTrue(log._receive(subscription('STOP')))
        self.assertTrue(receive_subscription(self.env, profile='another'))
        self.assertTrue(receive_subscription(self.env, time='invalid'))
        self.assertFalse(log._latest('+12025550137', 'sms-default'))
        receive_subscription(self.env)
        event = log._latest('+12025550137', 'sms-default')
        user = new_test_user(self.env(su=True), login='sms-subscriptions',
                             groups='base.group_user,connect.group_user')
        with self.assertRaises(AccessError):
            event.with_user(user).read(['recipient'])
        with self.assertRaises(AccessError):
            log.create({'operation': 'start'})
        with self.assertRaises(AccessError):
            event.write({'blocked': False})
        with self.assertRaises(AccessError):
            event.unlink()


@tagged('post_install', '-at_install')
class TestTelnyxCatalogs(TelnyxTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.senders = cls.env['connect.telnyx.whatsapp_sender']
        cls.templates = cls.env['connect.telnyx.whatsapp_template']
        cls.agents = cls.env['connect.telnyx.rcs_agent']
        cls.wa = cls.senders.create({'number': '+12025550144', 'profile_about': 'Before sync'})
        cls.draft = cls.templates.create({'name': 'draft_template', 'body': 'Unsubmitted'})
        cls.template = cls.templates.create({'name': 'existing_template', 'telnyx_id': 'tpl-2'})
        cls.rcs = cls.agents.create({'agent_id': 'rcs-2', 'agent_name': 'Before sync'})

    @staticmethod
    def _page(*rows, page=1, pages=1, total=None):
        return {'data': list(rows), 'meta': {
            'page_number': page, 'total_pages': pages,
            'total_results': len(rows) if total is None else total,
        }}

    def test_new_rcs_composer_skips_disabled_default_after_sync(self):
        self.rcs.write({'enabled': True, 'is_default': True})
        composer = self.env['connect.telnyx.rcs_composer']
        rows = [{'agent_id': self.rcs.agent_id, 'enabled': False},
                {'agent_id': 'alternative', 'enabled': True}]
        with patch.object(Settings, '_telnyx_api_request', return_value=self._page(*rows)) as api:
            self.agents.sync()
            other = self.agents.search([('agent_id', '=', 'alternative')]).ensure_one()
            self.assertEqual(composer.default_get(['rcs_agent_id'])['rcs_agent_id'], other.id)
            rows[1]['enabled'] = False
            api.return_value = self._page(*rows)
            self.agents.sync()
            self.assertFalse(composer.default_get(['rcs_agent_id']).get('rcs_agent_id'))

    def test_two_pages_preserve_local_references_and_remove_stale_mirrors(self):
        stale = self.senders.create({'number': '+12025550145'})
        stale_template = self.templates.create({'name': 'gone', 'telnyx_id': 'old'})
        stale_agent = self.agents.create({'agent_id': 'old-rcs'})
        catalogs = {
            'whatsapp/phone_numbers': [
                {'phone_number': '+12025550143'},
                {'phone_number': self.wa.number, 'phone_number_id': 'updated'}],
            'whatsapp/message_templates': [
                {'id': 'tpl-1', 'name': 'first_template', 'language': 'en', 'category': 'UTILITY'},
                {'id': 'tpl-2', 'name': self.template.name, 'language': 'en', 'category': 'UTILITY',
                 'components': [{'type': 'BODY', 'text': 'Updated'}]}],
            'messaging/rcs/agents': [
                {'agent_id': 'rcs-1', 'agent_name': 'First'},
                {'agent_id': 'rcs-2', 'agent_name': 'Updated', 'enabled': True}],
        }
        calls = []

        def fetch(method, path, params, **kwargs):
            self.assertEqual(method, 'GET')
            self.assertEqual(params['page[size]'], 100)
            page = params['page[number]']
            calls.append((path, page))
            return self._page(catalogs[path][page - 1], page=page, pages=2, total=2)

        with patch.object(type(self.senders), '_fetch_profile'), patch.object(
                Settings, '_telnyx_api_request', side_effect=fetch):
            self.senders.sync()
            self.templates.sync()
            self.agents.sync()
        self.assertEqual(calls, [(path, page) for path in catalogs for page in (1, 2)])
        self.assertEqual(self.wa.phone_number_id, 'updated')
        self.assertEqual(self.template.body, 'Updated')
        self.assertEqual(self.rcs.agent_name, 'Updated')
        self.assertTrue(self.rcs.enabled)
        self.assertTrue(self.draft.exists())
        for rec in (stale, stale_template, stale_agent):
            self.assertFalse(rec.exists())

    def test_template_sync_never_claims_another_business_account_draft(self):
        self.draft.waba_id = 'original'
        row = {'id': 'other-template', 'name': self.draft.name, 'language': self.draft.language,
               'category': 'UTILITY', 'whatsapp_business_account': {'id': 'other'},
               'components': [{'type': 'BODY', 'text': 'Other account'}]}
        with patch.object(Settings, '_telnyx_api_request', return_value=self._page(row)):
            self.templates.sync()
        self.assertFalse(self.draft.telnyx_id)
        self.assertEqual(self.draft.body, 'Unsubmitted')
        self.assertEqual(self.templates.search([('telnyx_id', '=', row['id'])]).waba_id, 'other')

    def test_incomplete_or_unstable_inventory_leaves_mirrors_untouched(self):
        row = {'phone_number': self.wa.number, 'phone_number_id': 'changed'}
        first = self._page(row, pages=2, total=2)
        other = {'phone_number': '+12025550123'}
        for replies in (
                [None], [{}], [{'data': []}], [dict(self._page(), errors=['pending'])],
                [dict(self._page(), data=None)], [self._page(page=True)],
                [self._page(total=False)], [self._page(pages=-1)], [self._page(pages=101)],
                [self._page(total=1)], [self._page({})], [self._page({'phone_number': 'broken'})],
                [self._page(row, total=2)], [first, UserError('unavailable')],
                [first, self._page(other, pages=2, total=2)],
                [first, self._page(row, page=2, pages=2, total=2)],
                [first, self._page(other, page=2, pages=3, total=2)],
                [first, self._page(other, page=2, pages=2, total=3)]):
            with self.subTest(replies=replies), patch.object(
                    Settings, '_telnyx_api_request', side_effect=replies), self.assertRaises(UserError):
                self.senders.sync()
            self.assertTrue(self.wa.exists())
            self.assertFalse(self.wa.phone_number_id)
        for model, record in ((self.templates, self.template), (self.agents, self.rcs)):
            with patch.object(Settings, '_telnyx_api_request', return_value=self._page({})), \
                    self.assertRaises(UserError):
                model.sync()
            self.assertTrue(record.exists())

    def test_excluded_sender_survives_changes_and_empty_inventory(self):
        self.wa.no_sync = True
        rows = [self._page({'phone_number': self.wa.number, 'phone_number_id': 'changed'}),
                self._page(pages=0), self._page(pages=0)]
        with patch.object(Settings, '_telnyx_api_request', side_effect=rows), patch.object(
                type(self.senders), '_fetch_profile') as profile:
            self.senders.sync()
            self.senders.sync()
            self.templates.sync()
        profile.assert_not_called()
        self.assertTrue(self.wa.exists())
        self.assertFalse(self.wa.phone_number_id)
        self.assertEqual(self.wa.profile_about, 'Before sync')
        self.assertFalse(self.template.exists())
        self.assertTrue(self.draft.exists())

    def test_profile_errors_do_not_change_details_or_messaging_profile(self):
        self.env['connect.settings'].sudo().set_param('telnyx_auto_sync', True)
        self.wa.messaging_profile_id = 'current'
        with patch.object(Settings, '_telnyx_api_request') as api:
            api.return_value = {'data': {'about': 'Other', 'profile_id': 'other', 'errors': ['denied']}}
            self.wa._fetch_profile()
            self.assertEqual(api.call_args.args[0], 'GET')
            self.assertEqual(self.wa.profile_about, 'Before sync')
            self.assertEqual(self.wa.messaging_profile_id, 'current')
            for response in ({'errors': ['denied']}, {'data': {'error': 'denied'}}):
                api.return_value = response
                with self.assertRaises(ValidationError), self.env.cr.savepoint():
                    self.wa.profile_about = 'Publish'
                self.assertEqual(api.call_args.args[0], 'PATCH')
                self.assertEqual(self.wa.profile_about, 'Before sync')
            api.return_value = {}
            self.wa.profile_about = 'Confirmed'
            self.assertEqual(self.wa.profile_about, 'Confirmed')

    def test_profile_only_updates_explicit_valid_fields_and_respects_exclusion(self):
        self.env['connect.settings'].sudo().set_param('telnyx_auto_sync', True)
        with patch.object(Settings, '_telnyx_api_request') as api:
            for response in ({}, {'errors': ['fail'], 'data': {'about': None}},
                             {'data': {'about': ['invalid']}}, {'data': {'address': 'New address'}}):
                api.return_value = response
                self.wa._fetch_profile()
                self.assertEqual(self.wa.profile_about, 'Before sync')
            self.assertEqual(self.wa.profile_address, 'New address')
            api.return_value = {'data': {'address': None}}
            self.wa._fetch_profile()
            self.assertFalse(self.wa.profile_address)
            self.assertEqual(api.call_count, 5)
            api.reset_mock()
            self.wa.write({'no_sync': True, 'profile_about': 'Local'})
            self.wa._fetch_profile()
            api.assert_not_called()
            self.assertEqual(self.wa.profile_about, 'Local')
            self.wa.write({'no_sync': False, 'profile_about': 'Publish'})
            api.assert_called_once()
            self.assertEqual(api.call_args.args[0], 'PATCH')
            self.assertEqual(api.call_args.kwargs['payload'], {'about': 'Publish'})
            self.wa.write({'profile_about': False})
            self.assertEqual(api.call_args.kwargs['payload'], {'about': ''})

    def test_whatsapp_without_sms_uses_synced_sender_profile_for_replies(self):
        from telnyx.types.message_whatsapp_response import Data

        customer = '+12025550147'
        self.env['connect.settings'].sudo().set_param('telnyx_messaging_profile_id', 'ordinary-sms')
        line = {'phone_number': self.wa.number, 'phone_number_id': 'wa-line', 'waba_id': 'business'}
        profile = {'phone_number_id': 'wa-line', 'profile_id': 'wa-profile'}
        with patch.object(Settings, '_telnyx_api_request', side_effect=[self._page(line), {'data': profile}]):
            self.senders.sync()
        self.assertFalse(self.wa.number_id)
        self.assertEqual(self.wa.messaging_profile_id, 'wa-profile')
        self.env['connect.message']._create_telnyx_inbound({
            'message_type': 'WhatsApp', 'from_number': customer, 'status': 'received',
            'to_number': self.wa.number, 'message_sid': 'wa-external-inbound'})
        with patch.object(Settings, 'get_telnyx_client') as api:
            send = api.return_value.with_options.return_value.messages.whatsapp
            send.return_value.data = Data(id='wa-external-outbound')
            receipt = self.wa.send_whatsapp(customer, 'Reply')
            self.assertEqual(send.call_args.kwargs['messaging_profile_id'], 'wa-profile')
            self.assertEqual(receipt.telnyx_sms_profile_sid, 'wa-profile')
            send.return_value.data = Data(id='wa-conflict', messaging_profile_id='ordinary-sms')
            self.assertFalse(self.wa.send_whatsapp(customer, 'Another reply', raise_on_error=False))
        with patch.object(Settings, '_telnyx_api_request') as api:
            api.return_value = {'data': dict(profile, phone_number_id='other', profile_id='other-profile')}
            self.wa._fetch_profile()
            self.assertEqual(self.wa.messaging_profile_id, 'wa-profile')
            api.return_value = {'data': dict(profile, profile_id='new-profile')}
            self.wa._fetch_profile()
            self.assertEqual(self.wa.messaging_profile_id, 'new-profile')
            api.return_value = {'data': dict(profile, profile_id=None)}
            self.wa._fetch_profile()
            self.assertFalse(self.wa.messaging_profile_id)
        with patch.object(Settings, '_telnyx_api_request', side_effect=[
                {'data': profile}, self._page(dict(line, waba_id='other-business')), {'data': {}}]):
            self.wa._fetch_profile()
            self.assertEqual(self.wa.messaging_profile_id, 'wa-profile')
            self.senders.sync()
            self.assertFalse(self.wa.messaging_profile_id)

    def test_template_submission_needs_a_matching_receipt(self):
        self.draft.waba_id = 'business'
        with patch.object(Settings, '_telnyx_api_request') as api:
            for response in ({}, {'data': None}, {'data': {'status': 'PENDING'}},
                             {'data': {'id': 'tpl'}, 'errors': [{'title': 'Pending'}]},
                             {'data': {'id': 'tpl', 'whatsapp_business_account': {'id': 'other'}}},
                             {'data': {'id': 'tpl', 'name': 'other'}}):
                api.return_value = response
                with self.assertRaisesRegex(ValidationError, 'unconfirmed'):
                    self.draft.create_in_telnyx()
                self.assertEqual(self.draft.status, 'unsubmitted')
                self.assertFalse(self.draft.telnyx_id)
            api.return_value = {'data': {'id': 'tpl'}}
            self.draft.create_in_telnyx()
            self.assertEqual((self.draft.telnyx_id, self.draft.status), ('tpl', 'PENDING'))

    def test_employee_cannot_sync_or_submit_a_template(self):
        user = new_test_user(self.env, login='catalog_reader', groups='base.group_user,connect.group_user')
        with patch.object(Settings, '_telnyx_api_request') as request:
            for record in (self.wa, self.draft, self.rcs):
                reader = record.with_user(user)
                self.assertTrue(has_access(reader, 'read'))
                self.assertFalse(has_access(reader, 'write'))
                with self.assertRaises(AccessError):
                    reader.action_sync()
            with self.assertRaises(AccessError):
                self.draft.with_user(user).create_in_telnyx()
            request.assert_not_called()

    def test_delayed_whatsapp_receipt_does_not_extend_reply_window(self):
        phone = '+12025550146'
        messages = self.env['connect.message'].with_user(self.env.ref('connect.user_connect_webhook'))
        for hours in (25, 23):
            at = fields.Datetime.now() - timedelta(hours=hours)
            payload = {'type': 'WHATSAPP', 'id': 'delayed-%s' % hours, 'received_at': at.isoformat() + 'Z',
                       'from': {'phone_number': phone}, 'to': [{'phone_number': self.wa.number}], 'text': 'Hello'}
            messages._telnyx_receive({'data': {'event_type': 'message.received', 'payload': payload}})
            if hours == 25:
                with self.assertRaises(ValidationError):
                    self.wa._check_conversation_window(phone)
            else:
                self.wa._check_conversation_window(phone)

    def test_only_a_received_message_to_the_selected_sender_opens_the_window(self):
        messages = self.env['connect.message']
        person = new_test_user(self.env, login='wa-receipts', groups='base.group_user,connect.group_user')
        phone = '+12025550146'
        values = {'message_type': 'WhatsApp', 'from_number': phone, 'status': 'received',
                  'to_number': self.wa.number, 'message_sid': 'manual-log'}
        messages.create(values)
        other = messages._create_telnyx_inbound(dict(
            values, to_number='+12025550141', message_sid='other-line'))
        with self.assertRaises(AccessError):
            other.with_user(person).write({'to_number': self.wa.number})
        with self.assertRaises(ValidationError):
            self.wa._check_conversation_window(phone)
        current = messages._create_telnyx_inbound(dict(values, message_sid='same-line'))
        self.wa._check_conversation_window(phone)
        self.env.cr.execute("UPDATE connect_message SET create_date = now() - interval '25 hours' WHERE id = %s",
                            [current.id])
        current.invalidate_recordset(['create_date'])
        with self.assertRaises(ValidationError):
            self.wa._check_conversation_window(phone)
        messages.with_user(self.env.ref('connect.user_connect_webhook')).sudo().create(
            dict(values, message_sid='before-upgrade'))
        self.wa._check_conversation_window(phone)

    def test_twilio_webhook_does_not_open_a_telnyx_whatsapp_window(self):
        messages = self.env['connect.message'].with_user(self.env.ref('connect.user_connect_webhook')).sudo()
        if 'account_sid' not in messages._fields:
            self.skipTest('Requires connect_twilio')
        customer = '+12025550146'
        messages.create({
            'message_type': 'WhatsApp', 'from_number': customer, 'status': 'received',
            'to_number': self.wa.number, 'message_sid': 'SM' + '3' * 32, 'account_sid': 'AC' + '1' * 32,
        })
        with self.assertRaisesRegex(ValidationError, 'No open WhatsApp window'):
            self.wa._check_conversation_window(customer)

    def test_approval_business_account_and_record_access_precede_delivery(self):
        self.template = self.template.with_context(telnyx_template_sync=TEMPLATE_SYNC)
        user = new_test_user(self.env, login='wa-writer', groups='base.group_user,connect.group_user')
        self.wa.waba_id = 'main-business'
        self.template.waba_id = self.wa.waba_id
        self.rcs.write({'enabled': True, 'profile_id': 'example'})
        reader = self.wa.with_user(user)
        customer = '+12025550147'
        with patch.object(Settings, 'get_telnyx_client') as get_client:
            with self.assertRaises(ValidationError):
                reader.send_whatsapp(customer, 'A', template=self.template)
            self.template.write({'status': 'APPROVED', 'waba_id': 'other-business'})
            with self.assertRaises(ValidationError):
                reader.send_whatsapp(customer, 'B', template=self.template)
            self.template.waba_id = self.wa.waba_id
            private = self.env['connect.settings'].search([], limit=1)
            for send in (reader.send_whatsapp, self.rcs.with_user(user).send_rcs):
                with self.assertRaises(AccessError):
                    send(customer, 'Restricted', res_model=private._name, res_id=private.id)
            contact = self.env['res.partner'].create({'name': 'Read-only contact'})
            self.assertTrue(has_access(contact.with_user(user), 'read'))
            with self.assertRaises(AccessError):
                reader.send_whatsapp(customer, 'Restricted', res_model='res.partner', res_id=contact.id)
            with self.assertRaises(AccessError):
                reader.send_whatsapp(customer, 'Missing', res_model='res.partner', res_id=2147483647)
            get_client.assert_not_called()

    def test_whatsapp_widget_formats_the_clicked_mobile_in_the_contact_country(self):
        company = self.env['res.company'].create({'name': 'Dutch office', 'country_id': self.env.ref('base.nl').id})
        contact = self.env['res.partner'].create({
            'name': 'French customer', 'country_id': self.env.ref('base.fr').id,
            'phone': '+33123456789', 'mobile': '0612345678'})
        wizard = self.env['connect.telnyx.whatsapp_composer'].sudo().with_company(company).with_context(
            active_model=contact._name, active_id=contact.id, default_phone=contact.mobile)
        values = wizard.default_get(['phone', 'res_model', 'res_id'])
        self.assertEqual((values['phone'], values['res_model'], values['res_id']),
                         ('+33612345678', contact._name, contact.id))

    def test_rcs_widget_formats_the_clicked_mobile_in_the_contact_country(self):
        company = self.env['res.company'].create({'name': 'Dutch office', 'country_id': self.env.ref('base.nl').id})
        contact = self.env['res.partner'].create({
            'name': 'French customer', 'country_id': self.env.ref('base.fr').id,
            'phone': '+33123456789', 'mobile': '0612345678'})
        wizard = self.env['connect.telnyx.rcs_composer'].sudo().with_company(company).with_context(
            active_model=contact._name, active_id=contact.id, default_phone=contact.mobile)
        self.assertEqual(wizard.default_get(['phone', 'res_model', 'res_id'])['phone'], '+33612345678')

    def test_rcs_widget_keeps_the_number_of_a_lead(self):
        if 'crm.lead' not in self.env:
            self.skipTest('CRM is optional')
        lead = self.env['crm.lead'].create({
            'name': 'French lead', 'country_id': self.env.ref('base.fr').id, 'phone': '0612345678'})
        wizard = self.env['connect.telnyx.rcs_composer'].sudo().with_context(
            active_model=lead._name, active_id=lead.id, default_phone='0612345678')
        self.assertEqual(wizard.default_get(['phone'])['phone'], '+33612345678')

    def test_database_error_in_chat_notes_keeps_the_transaction_usable(self):
        partner = self.env['res.partner'].create({'name': 'Chat note error'})

        def fail(records, **kwargs):
            records.env.cr.execute('SELECT 1 / 0', log_exceptions=False)

        with patch.object(type(partner), 'message_post', autospec=True, side_effect=fail):
            for sender in (self.wa, self.rcs):
                sender.chatter_post(partner._name, partner.id, self.env.user.partner_id.id, 'Sent')
                self.assertEqual(partner.search_count([('id', '=', partner.id)]), 1)

    def test_template_sync_keeps_unlisted_carrier_states_unsendable(self):
        base = {'language': 'en', 'category': 'UTILITY', 'components': [{'type': 'BODY', 'text': 'Text'}]}
        rows = [dict(base, id='state-%s' % index, name='state_%s' % index, status=status)
                for index, status in enumerate(('IN_APPEAL', 'PENDING_DELETION', 'APPROVED'))]
        rows.append(dict(base, id='category', name='legacy_category', category='TRANSACTIONAL'))
        with patch.object(Settings, '_telnyx_api_request', return_value=self._page(*rows)):
            self.templates.sync()
        found = {row.telnyx_id: row.status for row in self.templates.search([('telnyx_id', '!=', False)])}
        self.assertEqual(found, {'state-0': 'PENDING', 'state-1': 'DISABLED', 'state-2': 'APPROVED',
                                 'category': 'PENDING'})

    def test_chatter_reply_prefers_the_receiving_line_only_for_telnyx(self):
        phone = '+12025550149'
        messages = self.env['connect.message'].sudo()
        partner = self.env['res.partner'].create({'name': 'Reply test', 'phone': phone})
        default_wa = self.senders.create({'number': '+12025550145', 'is_default': True})
        default_rcs = self.agents.create({'agent_id': 'default-agent', 'enabled': True,
                                          'profile_id': 'ordinary', 'is_default': True})
        self.rcs.write({'enabled': True, 'profile_id': 'ordinary'})
        for channel, field, original, address, default, unavailable in (
                ('WhatsApp', 'whatsapp_sender_id', self.wa, self.wa.number, default_wa, {'no_sync': True}),
                ('RCS', 'rcs_agent_id', self.rcs, self.rcs.agent_id, default_rcs, {'enabled': False})):
            wizard = self.env['connect.telnyx.%s_composer' % channel.lower()]
            values = {'message_type': channel, 'message_sid': 'reply-' + channel, 'status': 'received',
                      'from_number': phone, 'to_number': address, 'res_model': partner._name, 'res_id': partner.id}
            post = partner.message_post(body='Question', message_type=channel)
            post.connect_message = messages._create_telnyx_inbound(values)
            reply = wizard.with_context(default_phone=phone, telnyx_reply_mail_id=post.id)
            self.assertEqual(wizard.default_get([field])[field], default.id)
            self.assertEqual(reply.default_get([field])[field], original.id)
            with patch.object(type(self.env['connect.telnyx.ai.messaging']), '_check_manual_sender',
                              side_effect=UserError('Reserved')):
                defaults = reply.default_get([field])
                self.assertFalse(defaults[field])
                self.assertTrue(defaults['choose_sender'])
            original.write(unavailable)
            self.assertFalse(reply.default_get([field])[field])
            # A different provider can have an inbound receipt with the same addresses.
            post.connect_message = messages.create(dict(values, message_sid='other-' + channel))
            self.assertEqual(reply.default_get([field])[field], default.id)

    def test_native_whatsapp_inbound_normalizes_before_assistant_check(self):
        messages = self.env['connect.message'].with_user(self.env.ref('connect.user_connect_webhook'))
        phone = '+12025550145'
        body = {'type': 'text', 'from': phone, 'text': {'body': 'Order ready?'}}
        payload = {'id': 'native-wa-text', 'type': 'WHATSAPP', 'to': self.wa.number, 'body': body}
        event = {'data': {'event_type': 'message.received', 'payload': payload}}
        with patch.object(type(self.env['connect.telnyx.ai.messaging']), '_owns_inbound_chat',
                          return_value=True) as owns, patch.object(type(self.env['res.partner']),
                                                                  'get_partner_by_number') as lookup:
            messages._telnyx_receive(event)
            self.assertEqual(owns.call_args.args[0]['to'], [{'phone_number': self.wa.number}])
            lookup.assert_not_called()
        self.assertEqual(payload['to'], self.wa.number)
        with patch.object(type(self.env['res.partner']), 'get_partner_by_number') as lookup:
            for change in ({'from': {'phone_number': '+12025550148'}},
                           {'body': dict(body, type='edit')}, {'body': dict(body, type='revoke')}):
                messages._telnyx_receive({'data': {'event_type': 'message.received', 'payload': dict(payload, **change)}})
            lookup.assert_not_called()
        messages._telnyx_receive(event)
        messages._telnyx_receive(event)
        row = messages.sudo().search([('message_sid', '=', payload['id'])]).ensure_one()
        self.assertEqual((row.from_number, row.to_number, row.body), (phone, self.wa.number, 'Order ready?'))
        self.wa._check_conversation_window(phone)

    def test_native_whatsapp_reads_button_replies_and_captions(self):
        from ..models.message import whatsapp_inbound

        for body, text in (
                ({'type': 'button', 'button': {'text': 'Confirm', 'payload': 'yes'}}, 'Confirm'),
                ({'type': 'interactive', 'interactive': {
                    'type': 'button_reply', 'button_reply': {'id': '1', 'title': 'Tomorrow'}}}, 'Tomorrow'),
                ({'type': 'interactive', 'interactive': {
                    'type': 'list_reply', 'list_reply': {'id': '2', 'title': 'Morning'}}}, 'Morning'),
                ({'type': 'image', 'image': {'id': 'x', 'caption': 'Broken pump'}}, 'Broken pump'),
                ({'type': 'location', 'location': {'latitude': 1}}, None),
                ({'type': ['image']}, None), ({}, None)):
            with self.subTest(body=body):
                self.assertEqual(whatsapp_inbound({'type': 'WHATSAPP', 'body': body}).get('text'), text)

    def test_inbound_chat_files_and_suggestions_reach_the_ledger(self):
        messages = self.env['connect.message'].with_user(self.env.ref('connect.user_connect_webhook'))
        phone = '+12025550145'
        photo = 'https://media.example.com/photo.jpg'
        whatsapp = {'type': 'WHATSAPP', 'to': self.wa.number}
        rcs = {'type': 'RCS', 'from': {'phone_number': phone}, 'to': [{'agent_id': self.rcs.agent_id}]}
        for index, (values, body, expected) in enumerate((
                (whatsapp, {'type': 'image', 'from': phone, 'image': {
                    'url': photo, 'mime_type': 'image/jpeg', 'caption': 'Broken pump'}},
                 ('Broken pump', photo, 'image/jpeg', 1)),
                (rcs, {'user_file': {'payload': {'file_uri': photo, 'mime_type': 'image/jpeg'}}},
                 (False, photo, 'image/jpeg', 1)),
                (rcs, {'suggestion_response': {'postback_data': 'yes', 'text': 'Confirm'}},
                 ('Confirm', False, False, 0)))):
            sid = 'chat-content-%s' % index
            with self.subTest(body=body):
                messages._telnyx_receive({'data': {'event_type': 'message.received', 'payload': dict(
                    values, id=sid, body=body)}})
                row = messages.sudo().search([('message_sid', '=', sid)]).ensure_one()
                self.assertEqual((row.body, row.media_url, row.media_content_type, row.num_media), expected)

    def test_native_whatsapp_body_id_threads_once_on_a_shared_sms_number(self):
        from telnyx.types.messaging_inbound_message_payload import MessagingInboundMessagePayload

        messages = self.env['connect.message'].sudo()
        phone = '+12025550145'
        chat, sms = self.env['res.partner'].create([{'name': 'Chat'}, {'name': 'SMS'}])
        values = {'from_number': self.wa.number, 'to_number': phone, 'status': 'sent',
                  'sender_user': self.env.uid, 'res_model': 'res.partner'}
        messages.create([dict(values, res_id=chat.id, message_type='WhatsApp'),
                         dict(values, res_id=sms.id, message_type='sms', telnyx_sent=True)])
        body = {'id': 'wa-body-id', 'foreign_id': 'meta-id', 'type': 'text',
                'from': phone, 'text': {'body': 'Chat reply'}}
        payload = MessagingInboundMessagePayload(type='WHATSAPP', to=self.wa.number, body=body).to_dict()
        webhook = messages.with_user(self.env.ref('connect.user_connect_webhook'))
        for event_id in ('delivery-1', 'delivery-2'):
            webhook._telnyx_receive({'data': {'id': event_id, 'event_type': 'message.received', 'payload': payload}})
        reply = messages.search([('message_sid', '=', body['id'])]).ensure_one()
        self.assertEqual((reply.res_id, reply.body), (chat.id, 'Chat reply'))
        self.wa._check_conversation_window(phone)
        webhook._telnyx_receive({'data': {'event_type': 'message.received', 'payload': {
            'id': 'shared-sms', 'type': 'SMS', 'text': 'SMS reply',
            'from': {'phone_number': phone}, 'to': [{'phone_number': self.wa.number}]}}})
        self.assertEqual(messages.search([('message_sid', '=', 'shared-sms')]).res_id, sms.id)

    def test_whatsapp_permission_does_not_follow_the_next_customer_or_sender(self):
        wizard = self.env['connect.telnyx.whatsapp_composer'].sudo().create({
            'whatsapp_sender_id': self.wa.id, 'phone': '+12025550145', 'ai_opt_in': True})
        wizard.phone = '+12025550146'
        self.assertFalse(wizard.ai_opt_in)
        wizard.ai_opt_in = True
        wizard.whatsapp_sender_id = self.senders.create({'number': '+12025550147'})
        self.assertFalse(wizard.ai_opt_in)

    def test_failure_after_document_deletion_skips_chatter(self):
        messages = self.env['connect.message'].sudo()
        row = messages.create({
            'message_sid': 'deleted-target', 'from_number': self.wa.number, 'to_number': '+12025550147',
            'message_type': 'WhatsApp', 'status': 'sent', 'sender_user': self.env.uid,
            'res_model': 'res.partner', 'res_id': 2147483647})
        with patch.object(type(self.wa), 'chatter_post') as post:
            messages._telnyx_receive({'data': {'event_type': 'message.finalized', 'payload': {
                'id': row.message_sid, 'to': [{'status': 'delivery_failed'}]}}})
            self.assertEqual(row.status, 'failed')
            post.assert_not_called()

    def test_whatsapp_preview_and_positional_parameters(self):
        self.template = self.template.with_context(telnyx_template_sync=TEMPLATE_SYNC)
        self.template.body = '{{2}} for {{1}} and {{2}}'
        wizard = self.env['connect.telnyx.whatsapp_composer']
        data = '{"2": "Order", "1": "Alex"}'
        self.assertEqual(wizard._render_preview(self.template.body, data), 'Order for Alex and Order')
        self.assertEqual(self.template._ordered_variable_values(data), ['Alex', 'Order'])
        for invalid in ('[]', 'null', '{'):
            self.assertEqual(wizard._render_preview(self.template.body, invalid), self.template.body)
            with self.assertRaises(ValidationError):
                self.template._ordered_variable_values(invalid)

    def test_chat_delivery_matches_route_and_advances_once(self):
        messages = self.env['connect.message'].sudo()
        customer = '+12025550147'
        for channel, sender, key in [('WhatsApp', self.wa, 'number'), ('RCS', self.rcs, 'agent_id')]:
            origin = 'phone_number' if channel == 'WhatsApp' else 'agent_id'
            vals = {'from_number': sender[key], 'to_number': customer, 'message_type': channel,
                    'status': 'sent', 'sender_user': self.env.uid, 'res_model': 'res.partner',
                    'res_id': self.env.user.partner_id.id}
            receipt, failed, opened = messages.create([
                dict(vals, message_sid=channel + suffix) for suffix in ('-ok', '-failed', '-opened')])

            def deliver(row, status, event='message.finalized', **changes):
                payload = {'id': row.message_sid, 'type': channel.upper(), 'from': {origin: sender[key]},
                           'to': [{'phone_number': customer, 'status': status}]}
                messages._telnyx_receive({'data': {'event_type': event, 'payload': dict(payload, **changes)}})

            for wrong in ({'direction': 'inbound'}, {'type': 'SMS'}, {'from': {origin: 'other'}},
                          {'to': [{'phone_number': '+12025550148', 'status': 'delivered'}]}):
                deliver(receipt, 'delivered', **wrong)
                self.assertEqual(receipt.status, 'sent')
            other = 'rcs' if channel == 'WhatsApp' else 'whatsapp'
            for invalid in (other, None, False, 1, [], {}, '', channel + ' '):
                deliver(receipt, 'delivered', type=invalid)
                self.assertEqual(receipt.status, 'sent')
            deliver(receipt, 'delivered', type=channel.lower())
            self.assertEqual(receipt.status, 'delivered')
            deliver(opened, 'delivered')
            deliver(opened, 'read', 'message.read', type=other)
            self.assertEqual(opened.status, 'delivered')
            deliver(opened, 'read', 'message.read', type=channel)
            self.assertEqual(opened.status, 'read')
            deliver(receipt, 'read', type=channel)
            deliver(failed, 'delivery_failed', 'message.read')
            self.assertEqual(failed.status, 'sent')
            deliver(receipt, 'sent', 'message.sent')
            deliver(receipt, 'delivery_failed')
            self.assertEqual(receipt.status, 'read')
            self.assertFalse(receipt.has_error)
            with patch.object(type(sender), 'chatter_post', autospec=True) as post:
                deliver(failed, 'delivery_failed')
                deliver(failed, 'delivery_failed')
                deliver(failed, 'delivered')
                post.assert_called_once()
                self.assertEqual(post.call_args.args[0], sender)
            self.assertEqual(failed.status, 'failed')
            self.assertTrue(failed.has_error)

    def test_chat_submission_rejects_a_different_recipient_and_keeps_queue_state(self):
        from telnyx.types.message_whatsapp_response import Data as WhatsApp
        from telnyx.types.messages.rc_send_response import Data as RCS

        self.rcs.write({'enabled': True, 'profile_id': 'chat-profile'})
        customer = '+12025550147'
        self.env['connect.message']._create_telnyx_inbound({
            'message_type': 'WhatsApp', 'from_number': customer, 'status': 'received',
            'to_number': self.wa.number, 'message_sid': 'manual-inbound'})
        with patch.object(Settings, 'get_telnyx_client') as api:
            client = api.return_value.with_options.return_value.messages
            for channel, model, method, send in (
                    ('WhatsApp', WhatsApp, client.whatsapp, self.wa.send_whatsapp),
                    ('RCS', RCS, client.rcs.send, self.rcs.send_rcs)):
                data = {'id': channel + '-queued', 'type': channel, 'messaging_profile_id': 'chat-profile'}
                method.return_value.data = model(**data, to=[{'phone_number': '+12025550148'}])
                self.assertFalse(send(customer, 'Test', raise_on_error=False))
                method.return_value.data = model(**data, to=[{'phone_number': customer, 'status': 'queued'}])
                api.return_value.with_options.reset_mock()
                row = send(customer, 'Test')
                api.return_value.with_options.assert_called_once_with(max_retries=0)
                self.assertEqual((row.status, row.telnyx_sms_profile_sid), ('queued', 'chat-profile'))

    def test_manual_whatsapp_uses_the_operator_and_plain_text(self):
        operator = new_test_user(self.env, login='wa-operator',
                                 groups='base.group_user,base.group_partner_manager,connect.group_user')
        customer = self.env['res.partner'].create({'name': 'Manual contact', 'phone': '+12025550149'})
        self.env['connect.message']._create_telnyx_inbound({
            'message_type': 'WhatsApp', 'from_number': customer.phone, 'status': 'received',
            'to_number': self.wa.number, 'message_sid': 'agent-inbound'})
        client = Mock()
        client.with_options.return_value.messages.whatsapp.return_value.data = Mock(id='agent-outbound', errors=[])
        sender = self.wa.with_user(operator).with_context(default_telnyx_received_id='ignored')
        with patch.object(Settings, 'get_telnyx_client', return_value=client):
            receipt = sender.send_whatsapp(
                customer.phone, 'Size <b>large</b>', res_model='res.partner', res_id=customer.id)
        client.with_options.return_value.messages.whatsapp.assert_called_once()
        self.assertEqual(receipt.sender_user, operator)
        self.assertFalse(receipt.telnyx_received_id)
        post = customer.message_ids.filtered(lambda m: m.message_type == 'WhatsApp')
        self.assertEqual(post.author_id, operator.partner_id)
        self.assertIn('&lt;b&gt;large&lt;/b&gt;', str(post.body))
