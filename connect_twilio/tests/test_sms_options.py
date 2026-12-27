"""SMS choices, Twilio-reported usage and explicit text-only MMS."""

from odoo.addons.connect import compat
from datetime import datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from .common import fixture_number
from .service_http import ACCOUNT, AI, OTHER, PHONE, PN, SERVICE, ServiceSendHTTP
from .test_messaging_service import ServiceCommon

DESTINATION = '+12025550143'
TEXT = 'Your “order” is ready.'


@tagged('at_install', '-post_install')
class TestSmsOptions(ServiceCommon):
    http = ServiceSendHTTP

    def setUp(self):
        super().setUp()
        self.startPatcher(patch.object(type(self.settings), '_get_message_provider', return_value='twilio'))
        self.link(pool=True)
        self.settings.write({'twilio_sms_service_id': self.service.id, 'twilio_sms_policy': 'pool'})
        self.messages = self.env['connect.message'].with_user(self.operator)

    def send(self, to=DESTINATION, **kw):
        return self.messages.send(to, TEXT, **kw)

    def wizard(self, **kw):
        return self.env['sms.composer'].with_user(self.operator).create(dict({
            'composition_mode': 'numbers', 'numbers': DESTINATION, 'body': TEXT,
            'twilio_delivery_options': True}, **kw))

    def test_exclusion_applies_to_sms_mms_schedule_and_web_phone(self):
        blocked = self.env['phone.blacklist'].sudo().create({'number': DESTINATION})
        self.service.allow_text_mms = True
        later = fields.Datetime.now() + timedelta(days=1)
        for kw in ({}, {'twilio_as_mms': True}, {'twilio_send_at': later}):
            with self.assertRaisesRegex(ValidationError, 'phone blacklist'):
                self.send(**kw)
        with self.assertRaisesRegex(ValidationError, 'phone blacklist'):
            self.wizard()._action_send_sms()
        self.assertFalse(self.api.changes)
        blocked.active = False
        self.assertTrue(self.send().message_sid)
        self.assertEqual(len(self.api.changes), 1)

    def test_failure_after_exclusion_and_unrelated_receipt(self):
        msg = self.send()
        msg.sudo()._apply_twilio_status('undelivered', '30003', 'unavailable')
        self.env['phone.blacklist'].sudo().create({'number': DESTINATION})
        self.assertIn('phone blacklist', msg.twilio_exclusion_notice)
        with self.assertRaisesRegex(ValidationError, 'phone blacklist'):
            msg.action_retry()
        self.assertFalse(msg.twilio_retried)
        self.assertEqual(len(self.api.changes), 1)
        msg.sudo().sender_user = self.env.user
        self.assertFalse(msg.twilio_exclusion_notice)
        self.assertIn('phone blacklist', msg.with_user(self.env.user).twilio_exclusion_notice)

    def test_pending_schedule_is_not_silently_canceled(self):
        msg = self.send(twilio_send_at=fields.Datetime.now() + timedelta(days=1))
        self.env['phone.blacklist'].sudo().create({'number': DESTINATION})
        self.assertIn('still scheduled', msg.twilio_exclusion_notice)
        self.assertEqual(msg.status, 'scheduled')
        self.assertEqual(len(self.api.changes), 1)
        msg.action_twilio_cancel()
        self.assertEqual(msg.status, 'canceled')
        self.assertFalse(msg.twilio_exclusion_notice)

    def test_changed_provider_explains_blocked_retry_and_preserves_receipt(self):
        msg = self.send()
        msg.sudo()._apply_twilio_status('failed', '30003', 'unavailable')
        with patch.object(type(self.settings), '_get_message_provider', return_value='other'), \
                patch.object(type(msg), 'send') as send:
            self.assertIn('Select Twilio', msg.twilio_exclusion_notice)
            with self.assertRaisesRegex(ValidationError, 'original messaging provider'):
                msg.action_retry()
            send.assert_not_called()
            self.assertFalse(msg.twilio_retried)
            self.env['phone.blacklist'].sudo().create({'number': DESTINATION})
            compat.invalidate_recordset(msg, ['twilio_exclusion_notice'])
            self.assertIn('phone blacklist', msg.twilio_exclusion_notice)
        self.assertEqual(len(self.api.changes), 1)

    def test_retry_notice_handles_an_ambiguous_provider_but_cancel_stays_available(self):
        msg = self.send()
        msg.sudo()._apply_twilio_status('undelivered', '30003', 'unavailable')
        scheduled = self.send(twilio_send_at=fields.Datetime.now() + timedelta(days=1))
        with patch.object(type(self.settings), '_get_message_provider', side_effect=UserError('Choose a provider')):
            self.assertIn('Select Twilio', msg.twilio_exclusion_notice)
            self.assertFalse(scheduled.twilio_exclusion_notice)
            scheduled.action_twilio_cancel()
            self.assertEqual(scheduled.status, 'canceled')
        compat.invalidate_recordset(msg, ['twilio_exclusion_notice'])
        self.assertFalse(msg.twilio_exclusion_notice)

    def test_provider_opt_out_never_unblocks_old_retry(self):
        msg = self.send()
        msg.sudo()._apply_twilio_status('failed', '21610', 'private provider detail')
        self.assertIn('opt-out', msg.twilio_exclusion_notice)
        self.assertNotIn('private', msg.error_message)
        with self.assertRaisesRegex(ValidationError, 'opt-out'):
            msg.action_retry()
        self.assertFalse(self.env['phone.blacklist'].sudo().search_count([('number', '=', DESTINATION)]))
        self.assertEqual(len(self.api.changes), 1)

    def test_immediate_opt_out_rejection_does_not_expose_provider_text(self):
        self.api.unsubscribed = True
        with self.assertRaisesRegex(ValidationError, 'opt-out') as error:
            self.send()
        self.assertNotIn('private', str(error.exception))
        self.assertEqual(len(self.api.changes), 1)
        self.assertFalse(self.api.sent)

    def test_accepted_with_opt_out_status_retains_safe_reason(self):
        self.api.on_send = lambda row: row.update(status='failed', error_code=21610, error_message='private')
        msg = self.send()
        self.assertIn('opt-out', msg.twilio_exclusion_notice)
        self.assertEqual(msg.error_code, '21610')
        self.assertNotIn('private', msg.error_message)

    def test_single_address_cannot_select_another_transport(self):
        for number in ('whatsapp:' + DESTINATION, 'rcs:' + DESTINATION, DESTINATION + ',' + DESTINATION):
            with self.assertRaisesRegex(ValidationError, 'international phone'):
                self.send(number)
        self.assertFalse(self.api.changes)

    def test_sms_composer_offers_privacy_only_when_configured(self):
        self.assertFalse(self.wizard().twilio_can_redact)
        self.service.allow_sms_redaction = True
        self.api.service['sticky_sender'] = False
        composer = self.wizard(twilio_hide_text=True, twilio_mask_recipient=True)
        self.assertTrue(composer.twilio_can_redact)
        composer._action_send_sms()
        data = self.api.changes[-1][2]
        self.assertEqual((data['ContentRetention'], data['AddressRetention']), ('discard', 'obfuscate'))
        with self.assertRaises(ValidationError):
            self.wizard(twilio_delivery_options=False, twilio_hide_text=True)._action_send_sms()
        self.assertEqual(len(self.api.changes), 1)

    def test_service_defaults_are_preserved(self):
        self.service.write({'validity_period': 300, 'smart_encoding': True})
        msg = self.send()
        self.assertFalse(msg.twilio_validity_period or msg.twilio_smart_encoding or msg.twilio_as_mms)
        self.assertEqual(msg.twilio_attempt, 1)
        self.assertFalse({'Attempt', 'ValidityPeriod', 'SmartEncoded', 'SendAsMms'} & self.api.changes[0][2].keys())
        self.assertEqual(self.service.validity_period, 300)

    def test_composer_encodes_explicit_options_only(self):
        wizard = self.wizard(twilio_smart_encoding='on', twilio_validity_period=45)
        wizard._action_send_sms()
        data = self.api.changes[0][2]
        self.assertEqual((data['To'], data['Body']), (DESTINATION, TEXT))
        self.assertEqual((data['SmartEncoded'], str(data['ValidityPeriod'])), ('true', '45'))
        self.assertNotIn('From', data)
        wizard.twilio_delivery_options = False
        wizard._onchange_delivery_options()
        self.assertFalse(wizard.twilio_smart_encoding or wizard.twilio_validity_period)
        self.assertEqual(len(self.api.changes), 1)

    def test_web_phone_uses_only_the_current_single_number(self):
        wizard = self.wizard(twilio_delivery_options=False)
        wizard.numbers = '+1 416 555 0199'
        wizard._action_send_sms()
        self.assertEqual(self.api.changes[0][2]['To'], '+14165550199')
        wizard.numbers = False
        with self.assertRaises(UserError):
            wizard._action_send_sms()
        wizard.numbers = DESTINATION + ',+14165550199'
        with self.assertRaisesRegex(ValidationError, 'one recipient'):
            wizard._action_send_sms()
        self.assertEqual(len(self.api.changes), 1)

    def test_explicit_false_and_manual_attempts_are_preserved(self):
        msg = self.send(twilio_smart_encoding='off', twilio_validity_period=1)
        for n in (2, 3):
            msg.sudo()._apply_twilio_status('undelivered', '30003', 'unavailable')
            msg.action_retry()
            sid = list(self.api.sent)[-1]
            msg = self.messages.search([('message_sid', '=', sid)])
            self.assertEqual(msg.twilio_attempt, n)
            self.assertEqual(msg.twilio_smart_encoding, 'off')
            payload = self.api.changes[-1][2]
            self.assertEqual((str(payload['Attempt']), str(payload['ValidityPeriod'])), (str(n), '1'))
            self.assertEqual(payload['SmartEncoded'], 'false')
        self.assertEqual(len(self.api.changes), 3)

    def test_options_fail_before_io_and_no_rpc_retry_origin(self):
        count = len(self.api.calls)
        for options in ({'twilio_validity_period': 36001}, {'twilio_validity_period': -1},
                        {'twilio_validity_period': True}, {'twilio_validity_period': '30'},
                        {'twilio_smart_encoding': 'true'}, {'twilio_smart_encoding': []},
                        {'twilio_as_mms': 1}, {'_twilio_previous_sms': 5},
                        {'twilio_smart_encoding': 'on', 'twilio_composer_id': 2},
                        {'twilio_validity_period': 60, 'whatsapp': True},
                        {'twilio_validity_period': 60, 'twilio_rcs': True}):
            with self.subTest(options=options), self.assertRaises(ValidationError):
                self.send(**options)
        self.settings.twilio_region = 'ie1'
        with self.assertRaises(ValidationError):
            self.send('+35315550188', twilio_smart_encoding='off')
        self.assertEqual(len(self.api.calls), count)

    def test_scheduled_sms_keeps_queue_seconds_separate_from_send_at(self):
        later = fields.Datetime.now() + timedelta(days=1)
        msg = self.send(twilio_send_at=later, twilio_validity_period=36000)
        self.assertEqual(msg.twilio_send_at, later)
        data = self.api.changes[0][2]
        self.assertEqual(str(data['ValidityPeriod']), '36000')
        self.assertEqual(data['ScheduleType'], 'fixed')
        self.assertNotIn('SmartEncoded', data)

    def test_text_mms_requires_enabled_service_and_eligible_country(self):
        self.assertFalse(self.wizard().twilio_can_text_mms)
        with self.assertRaisesRegex(ValidationError, 'not enabled'):
            self.send(twilio_as_mms=True)
        self.service.allow_text_mms = True
        self.assertTrue(self.wizard().twilio_can_text_mms)
        for number in ('+447700900126', '+12425550101', 'bad'):
            with self.subTest(number=number), self.assertRaises(ValidationError):
                self.send(number, twilio_as_mms=True)
        for extra in ({'twilio_feedback': True}, {'twilio_smart_encoding': 'off'},
                      {'twilio_validity_period': 12}, {'twilio_send_at': fields.Datetime.now()}):
            with self.assertRaises(ValidationError):
                self.send(twilio_as_mms=True, **extra)
        self.settings.twilio_sms_service_id = False
        with self.assertRaises(ValidationError):
            self.send(twilio_as_mms=True, outgoing_callerid=PHONE)
        self.service.action_unlink_service()
        self.assertFalse(self.service.allow_text_mms)
        self.assertFalse(self.api.changes)

    def test_explicit_mms_uses_one_request_without_upload_or_second_sms(self):
        self.service.allow_text_mms = True
        self.wizard(twilio_as_mms=True)._action_send_sms()
        for to in ('+14165550199', '+61491570006'):
            msg = self.send(to, twilio_as_mms=True)
            self.assertEqual((msg.message_type, msg.twilio_as_mms), ('mms', True))
        self.assertEqual(len(self.api.changes), 3)
        for _, _, data in self.api.changes:
            self.assertEqual((data['SendAsMms'], data['Body']), ('true', TEXT))
            self.assertEqual(data['MessagingServiceSid'], SERVICE)
            self.assertFalse({'MediaUrl', 'From', 'SmartEncoded', 'ValidityPeriod'} & data.keys())

    def test_fixed_sender_capabilities_and_retry_recheck(self):
        self.service.allow_text_mms = True
        alpha = self.service.sender_ids.filtered(lambda m: m.sid == AI)
        self.settings.write({'twilio_sms_policy': 'fixed', 'twilio_sms_sender_id': alpha.id})
        with self.assertRaises(ValidationError):
            self.send(twilio_as_mms=True)
        self.settings.twilio_sms_sender_id = self.service.sender_ids.filtered(lambda m: m.sid == PN)
        self.api.members['PhoneNumbers']['capabilities'] = ['SMS']
        with self.assertRaisesRegex(ValidationError, 'pool changed'):
            self.send(twilio_as_mms=True)
        self.api.members['PhoneNumbers']['capabilities'] = ['SMS', 'MMS']
        msg = self.send(twilio_as_mms=True)
        self.assertEqual(self.api.changes[-1][2]['From'], PHONE)
        msg.sudo()._apply_twilio_status('failed', '30003', '')
        self.service.allow_text_mms = False
        with self.assertRaisesRegex(ValidationError, 'not enabled'):
            msg.action_retry()
        self.assertFalse(msg.twilio_retried)
        self.assertEqual(len(self.api.changes), 1)

    def test_usage_pending_final_and_access(self):
        self.api.on_send = lambda row: row.update(num_segments='0', price=None, price_unit='USD')
        msg = self.send(twilio_smart_encoding='on')
        self.assertFalse(msg.twilio_num_segments or msg.twilio_sent_at or msg.sudo().twilio_reported_price)
        self.assertNotIn('twilio_reported_price', self.messages.fields_get())
        with self.assertRaises(AccessError):
            msg.read(['twilio_reported_price'])
        row = self.api.sent[msg.message_sid]
        row.update({'status': 'delivered', 'from': PHONE, 'num_segments': '2', 'body': 'Your "order" is ready.',
                    'price': '-0.01640', 'price_unit': 'usd', 'date_sent': 'Tue, 01 Dec 2026 08:03:00 +0000'})
        msg.action_twilio_refresh()
        self.assertEqual(msg.body, TEXT)
        self.assertEqual(msg.twilio_num_segments, 2)
        self.assertEqual(msg.twilio_sent_at, datetime(2026, 12, 1, 8, 3))
        self.assertEqual(msg.with_user(self.manager).twilio_reported_price, '-0.01640 USD')
        row.update(num_segments='0', price=None, date_sent=None)
        msg.action_twilio_refresh()
        self.assertEqual((msg.twilio_num_segments, msg.sudo().twilio_reported_price), (2, '-0.01640 USD'))
        row.update(price='0.0000', price_unit='eur')
        msg.action_twilio_refresh()
        self.assertEqual(msg.sudo().twilio_reported_price, '0.0000 EUR')

    def test_untrusted_or_unrelated_usage_is_ignored(self):
        self.api.on_send = lambda row: row.update(num_segments='99999999999', price='NaN', price_unit='usd')
        msg = self.send()
        row = self.api.sent[msg.message_sid]
        for extra in ({'account_sid': OTHER}, {'to': fixture_number(72)}, {'messaging_service_sid': 'MG' + uuid4().hex}):
            with patch.dict(row, dict(extra, price='-2', price_unit='USD', num_segments='3')):
                with self.assertRaises(UserError):
                    msg.action_twilio_refresh()
        row.update(price='-1', price_unit='bad unit', num_segments='<x>')
        msg.action_twilio_refresh()
        self.assertFalse(msg.twilio_num_segments or msg.sudo().twilio_reported_price)
        with self.assertRaises(AccessError):
            msg.twilio_num_segments = 200
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self.messages.with_context(default_twilio_attempt=22).create({
                'from_number': PHONE, 'to_number': DESTINATION, 'body': 'Injected'})

    def test_incoming_segments_require_a_verified_callback(self):
        for verified in (False, True):
            sid = 'SM' + uuid4().hex
            self.env['connect.message']._receive_twilio(dict(
                MessageSid=sid, AccountSid=ACCOUNT, MessageStatus='received', From=DESTINATION,
                To=PHONE, MessagingServiceSid=SERVICE, Body=TEXT, NumSegments='2',
                Price='-9', PriceUnit='USD'), verified=verified)
            msg = self.env['connect.message'].search([('message_sid', '=', sid)])
            self.assertEqual(msg.twilio_num_segments, 2 if verified else 0)
            self.assertFalse(msg.twilio_reported_price)

    def test_direct_receipt_must_match_before_using_usage(self):
        self.settings.twilio_sms_service_id = False
        for wrong in ({'from': fixture_number(91)}, {'to': fixture_number(92)}):
            self.api.on_send = lambda row: row.update(wrong, price='-2.825', price_unit='USD', num_segments='4')
            msg = self.send(outgoing_callerid=PHONE)
            self.assertEqual(msg.status, 'unconfirmed')
            self.assertFalse(msg.message_sid or msg.sudo().twilio_reported_price or msg.twilio_num_segments)
        self.api.on_send = lambda row: row.update(price='-0.0075', price_unit='USD', num_segments='1')
        msg = self.send(outgoing_callerid=PHONE)
        self.assertEqual(msg.sudo().twilio_reported_price, '-0.0075 USD')
        self.assertEqual(msg.twilio_num_segments, 1)
        self.assertEqual(len(self.api.changes), 3)

    def test_retry_keeps_the_receipt_company_when_another_company_is_current(self):
        company = self.env.company
        second = self.env['res.company'].create({'name': 'Another current office'})
        messages = self.env['connect.message'].with_context(allowed_company_ids=[company.id, second.id])
        msg = messages.send(DESTINATION, TEXT)
        msg.sudo()._apply_twilio_status('undelivered', '30003', 'unavailable')
        msg.with_company(second).action_retry()
        new = messages.search([('account_sid', '=', ACCOUNT), ('to_number', '=', DESTINATION), ('id', '!=', msg.id)])
        self.assertEqual(len(new), 1)
        self.assertEqual(new.twilio_company_id, company)
        self.assertEqual(new.messaging_service_sid, SERVICE)
        self.assertEqual(self.api.changes[-1][2]['MessagingServiceSid'], SERVICE)

    def test_two_active_companies_require_the_document_service_to_be_current(self):
        company = self.env.company
        second = self.env['res.company'].create({'name': 'Different SMS route'})
        person = self.env['res.partner'].create({
            'name': 'Second office', 'phone': DESTINATION, 'company_id': second.id})
        messages = self.env['connect.message'].with_context(allowed_company_ids=[company.id, second.id])
        with self.assertRaisesRegex(ValidationError, 'document company'):
            messages.send(DESTINATION, TEXT, res_id=person.id, res_model='res.partner')
        self.assertFalse(self.api.changes)
        person.company_id = company
        with self.assertRaisesRegex(ValidationError, 'document company'):
            messages.with_company(second).send(DESTINATION, TEXT, res_id=person.id, res_model='res.partner')
        self.assertFalse(self.api.changes)
        msg = messages.send(DESTINATION, TEXT, res_id=person.id, res_model='res.partner')
        self.assertEqual(msg.twilio_company_id, company)
        self.assertEqual(msg.messaging_service_sid, SERVICE)
