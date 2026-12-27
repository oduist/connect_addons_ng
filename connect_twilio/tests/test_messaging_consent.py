"""Consent is account and route specific. A send never relies on contact export."""

import json
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from odoo.addons.connect.compat import has_access
from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from ..models.messaging_consent import CONSENT, HOLD, OUT, UNKNOWN, scope_valid
from ..models.rcs_route import is_agent
from .common import fixture_number, response
from .service_http import ACCOUNT, OTHER, PHONE, SERVICE, ServiceSendHTTP
from .test_messaging_service import ServiceCommon

NUMBER = fixture_number(49)


class ConsentHTTP(ServiceSendHTTP):
    outcome = 'ok'
    export_host = None

    def __call__(self, method, url, **kwargs):
        path = urlsplit(url).path
        if path not in ('/v1/Consents/Bulk', '/v1/Contacts/Bulk'):
            return super().__call__(method, url, **kwargs)
        self.export_host = urlsplit(url).netloc
        body = kwargs['data']
        self.calls.append((method, path, body, {}))
        self.items = [json.loads(v) for v in body['Items']]
        if self.outcome == 'timeout':
            raise TimeoutError('private receipt')
        if self.outcome == 'rejected':
            return response({'code': 20003, 'message': 'private receipt', 'status': 403}, 403)
        rows = [{'correlation_id': r['correlation_id'], 'error_code': 0, 'error_messages': []} for r in self.items]
        if self.outcome == 'partial':
            rows[0].update(error_code=30646, error_messages=['private receipt'])
        if self.outcome == 'duplicate':
            rows[-1] = rows[0]
        if self.outcome == 'missing':
            rows.pop()
        if self.outcome == 'foreign':
            rows[0]['correlation_id'] = 'another request'
        if self.outcome == 'malformed':
            rows[0]['error_code'] = False
        return response({'items': rows[::-1]}, 201)


@tagged('at_install', '-post_install')
class TestMessagingConsent(ServiceCommon):
    http = ConsentHTTP

    def setUp(self):
        super().setUp()
        self.startPatcher(patch.object(type(self.settings), '_get_message_provider', return_value='twilio'))
        self.link(pool=True)
        self.settings.write({'twilio_sms_service_id': self.service.id, 'twilio_sms_policy': 'pool',
                             'twilio_require_consent': False, 'twilio_manage_consent': False})
        self.messages = self.env['connect.message'].with_user(self.operator)
        self.registry_model = self.env[CONSENT].with_user(self.manager)

    def send(self, **kw):
        return self.messages.send(NUMBER, 'Opening hours', **kw)

    def reply(self, kind, verified=True, recovered=False, **extra):
        data = dict(AccountSid=ACCOUNT, MessageSid='SM' + uuid4().hex, MessagingServiceSid=SERVICE,
                    From=NUMBER, To=PHONE, Body='custom' if kind else 'stop', SmsStatus='received')
        if kind:
            data['OptOutType'] = kind
        data.update(extra)
        result = self.env['connect.message']._receive_twilio(
            data, verified=verified, recovered_at=fields.Datetime.now() if recovered else None)
        self.assertNotIn('<Message', result)
        return data['MessageSid']

    def records(self):
        return self.registry_model.search([('recipient', '=', NUMBER)], order='id')

    def test_every_accepted_rcs_agent_is_a_consent_scope(self):
        for agent in ('rcs:brand_agent', 'rcs:brand@example.org', 'rcs:' + 'a' * 255):
            self.assertTrue(is_agent(agent) and scope_valid(agent))
            message = self.env['connect.message'].create({
                'message_type': 'RCS', 'message_sid': 'SM' + uuid4().hex, 'account_sid': ACCOUNT,
                'from_number': NUMBER, 'to_number': agent, 'status': 'received', 'messaging_service_sid': SERVICE,
                'twilio_message_region': 'us1', 'twilio_verified_arrival': True})
            keyword = self.env[CONSENT].sudo()._inbound(message, {'Body': 'STOP', 'MessagingServiceSid': SERVICE})
            self.assertEqual(keyword, 'STOP')
            self.assertEqual(self.records().filtered(lambda r: r.sender == agent).decision, 'opt-out')
        self.assertFalse(scope_valid('rcs:brand agent'))

    def test_scopes_and_event_replays(self):
        self.reply('STOP')
        pair = self.records()
        self.assertEqual(set(pair.mapped('sender')), {PHONE, SERVICE})
        self.assertEqual(set(pair.mapped('decision')), {'opt-out'})
        self.assertEqual(pair._reason(ACCOUNT, 'us1', NUMBER, False, PHONE), OUT)
        self.assertFalse(pair._reason(ACCOUNT, 'us1', NUMBER, False, fixture_number(34)))
        self.assertFalse(pair._reason(ACCOUNT, 'ie1', NUMBER, False, PHONE))
        self.assertFalse(pair._reason(OTHER, 'us1', NUMBER, SERVICE, PHONE))
        self.assertFalse(pair._reason(ACCOUNT, 'us1', fixture_number(45), SERVICE, PHONE))
        self.assertEqual(set(pair.mapped('quiet_channel')), {'SMS'})
        self.reply('HELP')
        self.reply('START', ButtonPayload='reply')
        self.reply('START', verified=False)
        self.reply('START', recovered=True)
        self.reply(None, Body='START')
        self.reply('START', AccountSid=OTHER)
        self.reply('START', To='whatsapp:' + PHONE, From='whatsapp:' + NUMBER)
        self.assertEqual(set(pair.mapped('decision')), {'opt-out'})
        with self.assertRaisesRegex(ValidationError, 'opted out'):
            self.send()
        start = self.reply('START')
        self.assertEqual(set(pair.mapped('decision')), {'opt-in'})
        self.assertTrue(self.send().message_sid)
        self.reply(None, Body='  sToPall ')
        msg = self.env['connect.message'].search([('message_sid', '=', start)])
        msg.unlink()
        self.env.cr.execute("UPDATE connect_twilio_message_event SET create_date = now() - interval '8 days' "
                            "WHERE message_sid = %s", (start,))
        self.env['connect.twilio.message.event']._reconcile()
        self.reply('START', MessageSid=start)
        self.assertEqual(set(pair.mapped('decision')), {'opt-out'})
        self.assertEqual(len(self.api.changes), 1)

    def test_local_holds_and_strict_opt_in(self):
        self.settings.twilio_require_consent = True
        with self.assertRaisesRegex(ValidationError, 'No confirmed consent'):
            self.send()
        rec = self.registry_model.create({'recipient': NUMBER, 'sender': SERVICE})
        self.assertEqual(rec._reason(ACCOUNT, 'us1', NUMBER, SERVICE, PHONE), UNKNOWN)
        with self.assertRaises(ValidationError):
            rec.action_opt_in()
        rec.next_reference = 'Case 10'
        rec.action_opt_out()
        self.reply('START')
        self.assertTrue(rec.local_hold)
        with self.assertRaisesRegex(ValidationError, 'opted out'):
            self.send()
        rec.next_reference = 'Case 11'
        rec.action_opt_in()
        self.assertTrue(self.send().message_sid)
        self.assertFalse(rec.next_reference)
        self.assertFalse(self.env['phone.blacklist'].search_count([('number', '=', NUMBER)]))

    def test_scheduled_remains_cancelable_and_retry_is_blocked(self):
        old = self.send()
        old.sudo()._apply_twilio_status('failed', '30003', 'unavailable')
        scheduled = self.send(twilio_send_at=fields.Datetime.now() + timedelta(days=1))
        self.reply('STOP')
        self.assertIn('opted out', old.twilio_exclusion_notice)
        self.assertFalse(old.with_user(self.env.ref('connect.user_connect_webhook')).twilio_exclusion_notice)
        self.assertIn('still scheduled', scheduled.twilio_exclusion_notice)
        self.assertEqual(scheduled.status, 'scheduled')
        with self.assertRaisesRegex(ValidationError, 'opted out'):
            old.action_retry()
        with self.assertRaisesRegex(ValidationError, 'opted out'):
            self.send(twilio_send_at=fields.Datetime.now() + timedelta(days=1))
        self.assertFalse(old.twilio_retried)
        self.assertEqual(len(self.api.changes), 2)
        scheduled.action_twilio_cancel()
        self.assertEqual(scheduled.status, 'canceled')
        self.assertFalse(scheduled.twilio_exclusion_notice)

    def test_immediate_rejection_has_no_sid_but_prevents_the_next_attempt(self):
        self.api.unsubscribed = True
        try:
            self.send()
        except ValidationError as exc:
            self.assertIn('opt-out', str(exc))
        else:
            self.fail('expected a rejected POST')
        self.assertEqual(self.records().sender, SERVICE)
        self.api.unsubscribed = False
        with self.assertRaisesRegex(ValidationError, 'opted out'):
            self.send()
        self.assertEqual(len(self.api.changes), 1)

    def test_signed_receipt_and_unverified_mismatch(self):
        msg = self.send()
        event = self.env['connect.twilio.message.event']
        data = dict(AccountSid=ACCOUNT, MessageSid=msg.message_sid, MessageStatus='failed', ErrorCode='21610',
                    From=PHONE, To=NUMBER, MessagingServiceSid=SERVICE)
        event._ingest(data, verified=False)
        event._ingest(dict(data, To=fixture_number(11)), verified=True)
        self.assertFalse(self.records())
        event._ingest(data, verified=True)
        self.assertEqual(len(self.records()), 2)
        self.assertIn('opt-out', msg.twilio_exclusion_notice)
        self.reply('START')
        event._ingest(data, verified=True)
        self.assertTrue(self.send().message_sid)
        with self.assertRaisesRegex(ValidationError, 'opt-out'):
            msg.action_retry()

    def test_unknown_sender_and_direct_selection(self):
        self.reply(None, MessagingServiceSid=False)
        self.assertEqual(self.records().sender, PHONE)
        with self.assertRaisesRegex(ValidationError, 'opted out'):
            self.send()
        self.settings.twilio_sms_policy = 'caller'
        with self.assertRaisesRegex(ValidationError, 'opted out'):
            self.send(outgoing_callerid=PHONE)
        self.assertFalse(self.api.changes)
        self.assertFalse(self.records()._reason(ACCOUNT, 'us1', NUMBER, SERVICE, fixture_number(48)))

    def test_private_registry_and_provenance(self):
        self.reply('STOP')
        pair = self.records()
        for user in (self.operator, self.env.ref('connect.user_connect_webhook')):
            records = pair.with_user(user)
            for operation in ('read', 'create', 'write', 'unlink'):
                self.assertFalse(has_access(records, operation))
            for action in (records.action_opt_in, records.action_opt_out, records.action_export_consent,
                           records.action_export_contact):
                with self.assertRaises(AccessError):
                    action()
        with self.assertRaises(AccessError):
            pair.write({'decision': 'opt-in'})
        with self.assertRaises(AccessError):
            self.registry_model.with_context(default_decision='opt-in').create(
                {'recipient': fixture_number(47), 'sender': SERVICE})
        with self.assertRaises(UserError):
            pair.action_export_consent()
        self.settings.write({'twilio_manage_consent': True, 'account_sid': OTHER})
        with self.assertRaisesRegex(ValidationError, 'matching'):
            pair.action_export_consent()
        self.assertFalse(self.api.changes)

    def test_two_confirmations_are_required_and_a_partial_reply_is_correlated(self):
        self.reply('STOP')
        self.settings.twilio_manage_consent = True
        pair = self.records()
        for rec in pair:
            rec.write({'next_source': 'website', 'next_reference': 'case 20'})
            rec.action_opt_in()
        self.assertEqual(pair._reason(ACCOUNT, 'us1', NUMBER, SERVICE, PHONE), HOLD)
        self.api.outcome = 'partial'
        pair.action_export_consent()
        self.assertEqual(pair[0].sync_error, 'Twilio error 30646')
        self.assertEqual(pair[1].sync_state, 'confirmed')
        self.assertEqual(self.api.changes[-1][1], '/v1/Consents/Bulk')
        # Use the same global Accounts host as risk controls and quiet hours.
        self.assertEqual(self.api.export_host, 'accounts.twilio.com')
        self.assertEqual({i['sender_id'] for i in self.api.items}, {PHONE, SERVICE})
        for item in self.api.items:
            self.assertEqual(item['source'], 'website')
            self.assertEqual(item['status'], 'opt-in')
            self.assertEqual(item['contact_id'], NUMBER)
            self.assertTrue(item['date_of_consent'].endswith('Z'))
            self.assertEqual(len(item['correlation_id']), 32)
        with self.assertRaisesRegex(ValidationError, 'confirmation'):
            self.send()
        self.api.outcome = 'ok'
        pair[0].action_export_consent()
        self.assertTrue(self.send().message_sid)

    def test_uncertain_results_never_grant_a_send(self):
        self.reply('START')
        self.settings.twilio_manage_consent = True
        pair = self.records()
        for outcome in ('timeout', 'duplicate', 'missing', 'foreign', 'malformed'):
            self.api.outcome = outcome
            pair.action_export_consent()
            self.assertEqual(pair._reason(ACCOUNT, 'us1', NUMBER, SERVICE, PHONE), HOLD)
            self.assertNotIn('private', str(pair.mapped('sync_error')))
        self.assertFalse(self.api.sent)

    def test_rejected_export_keeps_the_previous_decision(self):
        self.reply('START')
        self.settings.twilio_manage_consent = True
        pair = self.records()
        pair.write({'country_code': 'US', 'zip_code': '10001'})
        self.api.outcome = 'rejected'
        for records, action in ((pair, 'action_export_consent'), (pair[0], 'action_export_contact')):
            with self.assertRaisesRegex(UserError, r'rejected the export \(20003\)') as caught:
                getattr(records, action)()
            self.assertNotIn('private', str(caught.exception))
        self.assertFalse(any(pair.mapped('sync_state')) or any(pair.mapped('contact_state')))
        self.assertFalse(pair._reason(ACCOUNT, 'us1', NUMBER, SERVICE, PHONE))

    def test_contact_is_separate_and_minimal(self):
        self.reply('STOP')
        self.settings.twilio_manage_consent = True
        pair = self.records()
        pair.write({'country_code': 'US', 'zip_code': '10001'})
        with self.assertRaises(ValidationError):
            pair.action_export_contact()
        pair[0].action_export_contact()
        self.assertEqual(self.api.changes[-1][1], '/v1/Contacts/Bulk')
        self.assertEqual(set(self.api.items[0]), {'contact_id', 'country_iso_code', 'zip_code', 'correlation_id'})
        self.assertEqual(pair[0].contact_state, 'confirmed')
        pair[0].zip_code = '90210'
        self.assertFalse(pair[0].contact_state)
        self.assertEqual(pair._reason(ACCOUNT, 'us1', NUMBER, SERVICE, PHONE), OUT)
