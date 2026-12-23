from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from ..models.twilio_api import TwilioTransport
from .common import fixture_number, response
from .service_http import ACCOUNT, AI, OTHER, PHONE, PN, SERVICE, WA, ServiceSendHTTP
from .test_message_media import PDF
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

    def test_sms_privacy_is_opt_in_and_does_not_override_retention(self):
        for option in ('twilio_discard_body', 'twilio_obfuscate_phone'):
            with self.assertRaisesRegex(ValidationError, 'not enabled'):
                self.send(**{option: True})
        self.assertFalse(self.api.changes)
        self.service.allow_sms_redaction = True
        self.api.service['sticky_sender'] = False
        for discard, obfuscate in ((False, False), (True, False), (False, True), (True, True)):
            msg = self.send(twilio_discard_body=discard, twilio_obfuscate_phone=obfuscate)
            body = self.api.changes[-1][2]
            self.assertEqual(body.get('ContentRetention'), 'discard' if discard else None)
            self.assertEqual(body.get('AddressRetention'), 'obfuscate' if obfuscate else None)
            self.assertNotIn('RiskCheck', body)
            self.assertEqual((msg.twilio_discard_body, msg.twilio_obfuscate_phone), (discard, obfuscate))
            self.assertEqual((msg.body, msg.to_number), ('Your order is ready.', self.customer))
            self.assertFalse(msg.twilio_redacted)
        self.assertEqual(len(self.api.changes), 4)

    def test_live_sticky_sender_check_is_read_only_and_fails_closed(self):
        self.service.write({'allow_sms_redaction': True, 'sticky_sender': False})
        for sticky in (True, None):
            self.api.service['sticky_sender'] = sticky
            with self.assertRaisesRegex(ValidationError, 'Sticky Sender'):
                self.send(twilio_obfuscate_phone=True)
        self.assertFalse(self.api.changes)
        self.api.service['sticky_sender'] = True
        self.send(twilio_discard_body=True)
        self.assertNotIn('AddressRetention', self.api.changes[-1][2])

    def test_no_privacy_downgrade_for_other_paths(self):
        self.service.allow_sms_redaction = True
        for invalid in (
                {'twilio_send_at': fields.Datetime.now() + timedelta(days=1)},
                {'twilio_feedback': True}, {'twilio_rcs': True}, {'twilio_composer_id': 1},
                {'twilio_shorten_urls': True}, {'twilio_as_mms': True}, {'whatsapp': True},
                {'content_sid': 'HX' + '1' * 32}, {'twilio_obfuscate_phone': 'retain'}):
            with self.assertRaises(ValidationError):
                self.send(twilio_discard_body=True, **invalid)
        self.settings.twilio_sms_service_id = False
        with self.assertRaises(ValidationError):
            self.send(outgoing_callerid=PHONE, twilio_discard_body=True)
        self.assertFalse(self.api.changes)

    def test_mask_is_valid_only_for_a_previously_bound_recipient_and_service(self):
        self.service.allow_sms_redaction = True
        self.api.service['sticky_sender'] = False
        msg = self.send(twilio_obfuscate_phone=True)
        masked = self.customer[:-4] + 'XXXX'
        for change in ({'To': '+9999999XXXX'}, {'To': masked.lower()}, {'MessagingServiceSid': False},
                       {'MessagingServiceSid': 'MG' + 'f' * 32}, {'To': self.customer[:-3] + 'XXX'}):
            self.receipt(msg.message_sid, **dict({'To': masked}, **change))
            self.assertEqual(msg.status, 'accepted')
            self.assertFalse(msg.twilio_actual_sender)
        self.receipt(msg.message_sid, To=masked)
        self.assertEqual((msg.status, msg.to_number, msg.twilio_actual_sender), ('delivered', self.customer, PHONE))
        normal = self.send(twilio_discard_body=True)
        self.receipt(normal.message_sid, To=masked)
        self.assertEqual(normal.status, 'accepted')
        self.assertFalse(normal.twilio_actual_sender)

    def test_masked_callback_before_commit_and_replay(self):
        self.api.service['sticky_sender'] = False
        self.service.allow_sms_redaction = True
        masked = self.customer[:-4] + 'XXXX'
        self.api.on_send = lambda row: self.receipt(row['sid'], To=masked)
        msg = self.send(twilio_obfuscate_phone=True)
        self.events._reconcile()
        self.receipt(msg.message_sid, To=masked)
        self.assertEqual((msg.status, msg.to_number, msg.twilio_actual_sender), ('delivered', self.customer, PHONE))
        self.assertEqual(len(self.api.changes), 1)

    def test_masked_refresh_keeps_the_local_copy_and_cannot_authorize_deletion(self):
        self.service.allow_sms_redaction = True
        self.api.service['sticky_sender'] = False
        msg = self.send(twilio_discard_body=True, twilio_obfuscate_phone=True)
        row = self.api.sent[msg.message_sid]
        row.update({'status': 'delivered', 'body': '', 'from': PHONE, 'to': self.customer[:-4] + 'XXXX'})
        msg.action_twilio_refresh()
        self.assertEqual((msg.status, msg.twilio_actual_sender), ('delivered', PHONE))
        self.assertEqual((msg.body, msg.to_number), ('Your order is ready.', self.customer))
        self.settings.twilio_allow_message_removal = True
        with self.assertRaises(AccessError):
            msg.action_twilio_redact()
        with self.assertRaisesRegex(UserError, 'addresses'):
            msg.with_user(self.manager).action_twilio_redact()
        for key, bad in [('sid', 'SM' + uuid4().hex), ('from', '+12025550144'), ('to', '+9999999XXXX'),
                         ('account_sid', 'AC' + uuid4().hex), ('messaging_service_sid', 'MG' + uuid4().hex),
                         ('direction', 'outbound-call')]:
            with patch.dict(row, {key: bad}), self.assertRaises(UserError):
                msg.action_twilio_refresh()
        self.assertEqual(len(self.api.changes), 1)

    def test_unconfirmed_privacy_request_cannot_be_manually_matched(self):
        self.api.service['sticky_sender'] = False
        self.service.allow_sms_redaction = True
        self.api.on_send = lambda row: row.update(to=self.customer[:-4] + 'XXXX')
        msg = self.send(twilio_obfuscate_phone=True)
        self.assertEqual(msg.status, 'unconfirmed')
        with self.assertRaises(AccessError):
            msg.action_twilio_match_send()
        admin = msg.with_user(self.manager)
        self.assertFalse(admin.message_sid or admin.twilio_can_match)
        admin.twilio_candidate_sid = next(iter(self.api.sent))
        with self.assertRaises(ValidationError):
            admin.action_twilio_match_send()

    def test_private_retry_must_keep_flags_and_still_be_allowed(self):
        self.api.service['sticky_sender'] = False
        self.service.allow_sms_redaction = True
        msg = self.send(twilio_discard_body=True, twilio_obfuscate_phone=True)
        msg.sudo()._apply_twilio_status('failed', '30003', 'unavailable')
        self.service.allow_sms_redaction = False
        with self.assertRaisesRegex(ValidationError, 'not enabled'):
            msg.action_retry()
        self.assertFalse(msg.twilio_retried)
        self.service.allow_sms_redaction = True
        msg.action_retry()
        self.assertEqual(len(self.api.changes), 2)
        for _, _, body in self.api.changes:
            self.assertEqual((body['ContentRetention'], body['AddressRetention']), ('discard', 'obfuscate'))

    def test_service_redaction_permission_does_not_follow_another_binding(self):
        with self.assertRaises(AccessError):
            self.service.with_user(self.operator).allow_sms_redaction = True
        self.service.allow_sms_redaction = True
        self.settings.twilio_sms_service_id = False
        self.service._clear_binding()
        self.assertFalse(self.service.allow_sms_redaction or self.service.sid)
        with self.assertRaisesRegex(ValidationError, 'Link a US1 service'):
            self.service.allow_sms_redaction = True
        self.assertFalse(self.api.changes)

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

    def test_pool_receipts_outlive_their_author_without_gaining_a_new_owner(self):
        pending = self.send()
        scheduled = self.send(twilio_send_at=fields.Datetime.now() + timedelta(days=1))
        batch = pending | scheduled
        self.assertFalse(any(batch.mapped('twilio_actual_sender')))
        batch.sudo().write({'sender_user': False})
        self.assertEqual(batch.mapped('direction'), ['outgoing', 'outgoing'])
        self.assertFalse(any(batch.mapped('twilio_own_send')))
        self.receipt(pending.message_sid)
        self.receipt(scheduled.message_sid, From='44220')
        self.assertEqual(batch.mapped('twilio_actual_sender'), [PHONE, '44220'])
        self.assertEqual(batch.mapped('status'), ['delivered', 'delivered'])
        self.assertEqual(batch.mapped('direction'), ['outgoing', 'outgoing'])
        self.assertFalse(any(batch.mapped('twilio_own_send')))
        self.assertEqual(len(self.api.changes), 2)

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

    def test_remote_rcs_added_after_refresh_blocks_sms_schedule_and_retry(self):
        failed = self.send()
        self.receipt(failed.message_sid, MessageStatus='failed')
        self.api.members['ChannelSenders'].update(sender='rcs:registered', sender_type='RCS')
        for action in (self.send, lambda: self.send(twilio_send_at=fields.Datetime.now() + timedelta(days=1)),
                       failed.action_retry):
            with self.assertRaisesRegex(ValidationError, 'Automatic SMS'):
                action()
        self.assertEqual(len(self.api.changes), 1)
        self.assertFalse(failed.twilio_retried)
        self.assertEqual(self.service.sender_ids.filtered(lambda m: m.kind == 'channel').address, WA)
        self.settings.twilio_sms_policy = 'caller'
        direct = self.send(outgoing_callerid=PHONE)
        self.assertEqual(direct.twilio_actual_sender, PHONE)
        self.assertEqual(len(self.api.changes), 2)

    def test_unavailable_channel_list_stops_before_submission(self):
        self.api.failure = '/v1/Services/%s/ChannelSenders' % SERVICE
        with self.assertRaisesRegex(ValidationError, 'No message was sent') as exc:
            self.send()
        self.assertNotIn('private', str(exc.exception))
        self.assertNotIn(SERVICE, str(exc.exception))
        self.assertFalse(self.api.changes)
        self.api.failure = None
        self.api.members['ChannelSenders'].update(sender_type=None)
        with self.assertRaisesRegex(ValidationError, 'Automatic SMS'):
            self.send()
        self.assertFalse(self.api.changes)

    def test_rcs_sender_on_second_page_stops_automatic_sms(self):
        rows = self.api.members['ChannelSenders']
        calls = []

        def pages(method, url, **kw):
            if not url.endswith('/ChannelSenders'):
                return self.api(method, url, **kw)
            self.assertEqual(method, 'GET')
            page = kw['params'].get('PageToken')
            calls.append(page)
            row = dict(rows, sid='XE' + uuid4().hex, sender_type='RCS', sender='rcs:late') if page else rows
            return response({'senders': [row], 'meta': {
                'key': 'senders', 'next_page_url': None if page else url + '?PageToken=second'}})

        with patch.object(TwilioTransport, 'request', side_effect=pages):
            with self.assertRaisesRegex(ValidationError, 'Automatic SMS'):
                self.send()
        self.assertEqual(calls, [None, 'second'])
        self.assertFalse(self.api.changes)

    def _stage_mms(self):
        self.settings.twilio_allow_uploads = True
        wizard = self.env['sms.composer'].with_user(self.operator).create({
            'composition_mode': 'numbers', 'numbers': self.customer, 'body': 'File'})
        wizard.twilio_upload_ids = self.env['ir.attachment'].with_user(self.operator).create({
            'name': 'attachment.pdf', 'raw': PDF, 'res_model': wizard._name, 'res_id': wizard.id})
        with patch.object(type(self.messages), '_twilio_after_commit', autospec=True) as staged:
            msg = self.send(twilio_composer_id=wizard.id)
        return msg.sudo(), staged.call_args.args[-1]

    def test_mms_checks_live_channels_after_commit_and_revokes_unused_urls(self):
        msg, payload = self._stage_mms()
        token = payload['media_url'][0].rsplit('/', 1)[-1]
        self.assertTrue(msg.twilio_media_ids._fetch_allowed(token))
        self.api.members['ChannelSenders'].update(sender='rcs:registered', sender_type='RCS')
        msg._twilio_submit_files(payload)
        self.assertFalse(msg.twilio_media_ids._fetch_allowed(token))
        self.assertFalse(msg.twilio_upload_attempted)
        self.assertTrue(msg.has_error)
        self.assertEqual(msg.status, 'failed')
        self.assertIn('not sent', msg.error_message)
        self.assertIn('sender pool', msg.error_message)
        self.assertNotIn(SERVICE, msg.error_message)
        self.api.pool.remove('ChannelSenders')
        msg._twilio_submit_files(payload)
        self.assertFalse(self.api.changes)
        ready, valid = self._stage_mms()
        ready._twilio_submit_files(valid)
        self.assertEqual(ready.status, 'accepted')
        self.assertEqual(len(self.api.changes), 1)
        self.assertNotIn('From', self.api.changes[0][2])

    def test_mms_stops_if_recipient_url_or_policy_changes(self):
        msg, payload = self._stage_mms()
        msg._twilio_submit_files(dict(payload, to=fixture_number(74)))
        self.assertEqual(msg.status, 'failed')
        msg, payload = self._stage_mms()
        link = payload['media_url'][0]
        msg._twilio_submit_files(dict(payload, media_url=[link.replace('site.example.org', 'other.example.org')]))
        self.assertFalse(msg.twilio_media_ids.fetch_digest)
        self.assertEqual(msg.status, 'failed')
        msg, payload = self._stage_mms()
        self.settings.twilio_sms_policy = 'caller'
        msg._twilio_submit_files(payload)
        self.assertEqual(msg.status, 'failed')
        self.assertFalse(self.api.changes)
