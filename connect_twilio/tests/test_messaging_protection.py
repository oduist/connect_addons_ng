"""Risk changes require a fresh review. Exercise actual SDK serialization."""

import json
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from ..models.messaging_consent import CONSENT, DEACTIVATED
from ..models.messaging_protection import matching_numbers, read_report
from .common import response
from .service_http import ACCOUNT, PHONE, SERVICE, ServiceSendHTTP
from .test_messaging_service import ServiceCommon

NUMBER = '+12025550144'
GEO = '/v1/Messaging/GeoPermissions'
INHERIT = GEO + '/Inheritance'
PUMP = '/v1/Messaging/SmsPumpingProtection'
SAFE = '/v1/SafeList/Numbers'
QUIET = '/v1/ComplianceSignals/Check'
REPORT = '/v1/Deactivations'
SIGNED = 'https://com-twilio-test-messaging-deactivations.s3.amazonaws.com/file.txt?signature=private'


class ProtectionHTTP(ServiceSendHTTP):
    def __init__(self):
        super().__init__()
        self.report_code = 307
        self.country = {'country_code': 'US', 'type': 'country', 'enabled': False, 'prefix': '+1', 'message': ''}
        self.inherit = False
        self.pump = {'protection_mode': 'disabled'}
        self.safe = {}
        self.quiet = {'isActive': False, 'reason': 'OUTSIDE_QUIET_HOURS'}
        self.error = 0

    def __call__(self, method, url, **kwargs):
        path = urlsplit(url).path
        if path not in (GEO, INHERIT, PUMP, SAFE, QUIET, REPORT):
            return super().__call__(method, url, **kwargs)
        body, params = kwargs.get('data') or {}, kwargs.get('params') or {}
        self.calls.append((method, path, body, params))
        if path == self.failure:
            return response({'code': 20403, 'message': 'sensitive error'}, 403)
        if path == GEO:
            if method == 'GET':
                return response({'permissions': [self.country]})
            value = json.loads(body['Permissions'][0])
            return response({'permissions': [dict(value, error_code=self.error, error_messages=[])]})
        if path == INHERIT:
            if method == 'PUT':
                self.inherit = body['inheritance']
            return response({'inheritance': self.inherit})
        if path == PUMP:
            if method == 'POST':
                self.pump = {'protection_mode': body['ProtectionMode']}
                if 'DefaultProtectionLevel' in body:
                    self.pump.update(default_protection_level=body['DefaultProtectionLevel'],
                                     message_intent=body['MessageIntent'],
                                     country_specific_protection_level=json.loads(body['CountrySpecificProtectionLevel']))
            return response(self.pump)
        if path == SAFE:
            phone = (body or params)['PhoneNumber']
            if method == 'POST':
                self.safe[phone] = 'GN' + uuid4().hex
            if phone not in self.safe:
                return response({'code': 20404, 'message': 'missing'}, 404)
            if method == 'DELETE':
                self.safe.pop(phone)
                return response(status=204)
            return response({'sid': self.safe[phone], 'phone_number': phone}, 201 if method == 'POST' else 200)
        if path == REPORT:
            return response({'redirect_to': SIGNED}, self.report_code)
        return response({'signals': {'quietHours': self.quiet}})


@tagged('at_install', '-post_install')
class TestMessagingProtection(ServiceCommon):
    http = ProtectionHTTP

    def setUp(self):
        super().setUp()
        self.startPatcher(patch.object(type(self.settings), '_get_message_provider', return_value='twilio'))
        self.link(pool=True)
        self.settings.write({'twilio_sms_service_id': self.service.id, 'twilio_sms_policy': 'pool',
                             'twilio_manage_protection': True, 'twilio_quiet_rule': 'off'})
        self.model = self.env[CONSENT].with_user(self.manager)
        self.panel = self.settings.with_user(self.manager)
        self.messages = self.env['connect.message'].with_user(self.operator)

    def review(self, kind, goal='read', **values):
        self.panel.write(dict(twilio_protection_kind=kind, twilio_protection_goal=goal, **values))
        self.panel.action_twilio_review_protection()
        return self.panel.with_context(twilio_review_revision=self.panel.twilio_protection_revision)

    def send(self, **kw):
        return self.messages.send(NUMBER, 'Opening hours', **kw)

    def test_geo_review_and_confirmation(self):
        self.review('geo')
        self.assertIn('US · disabled', self.panel.twilio_protection_preview)
        self.assertFalse(self.panel.twilio_protection_revision)
        planned = self.review('geo', 'on', twilio_protection_country='us')
        self.assertEqual(self.api.calls[-1][-1], {'CountryCode': 'US'})
        self.assertFalse(self.api.changes)
        with self.assertRaises(AccessError):
            planned.with_user(self.operator).action_twilio_apply_protection()
        with self.assertRaises(UserError):
            planned.with_user(self.env.user).action_twilio_apply_protection()
        with self.assertRaises(AccessError):
            self.panel.write({'twilio_protection_revision': 'forged'})
        self.api.country.update(enabled=True)
        with self.assertRaisesRegex(UserError, 'changed'):
            planned.action_twilio_apply_protection()
        self.assertFalse(self.api.changes)
        self.api.country.update(enabled=False)
        planned.action_twilio_apply_protection()
        self.assertEqual(self.api.changes[-1][:2], ('PATCH', GEO))
        self.assertEqual(json.loads(self.api.changes[-1][2]['Permissions'][0]),
                         {'country_code': 'US', 'type': 'country', 'enabled': True})
        with self.assertRaises(UserError):
            planned.action_twilio_apply_protection()
        self.assertEqual(len(self.api.changes), 1)
        self.api.error = 30649
        with self.assertRaisesRegex(UserError, 'country permission'):
            self.review('geo', 'on').action_twilio_apply_protection()

    def test_inheritance_and_disabled_writes(self):
        self.panel.twilio_manage_protection = False
        planned = self.review('inherit', 'on')
        with self.assertRaisesRegex(UserError, 'Enable changes'):
            planned.action_twilio_apply_protection()
        self.panel.twilio_manage_protection = True
        self.assertFalse(self.panel.twilio_protection_revision)
        self.review('inherit', 'on').action_twilio_apply_protection()
        self.assertEqual(self.api.changes[-1], ('PUT', INHERIT, {'inheritance': True}))
        self.review('inherit', 'off').action_twilio_apply_protection()
        self.assertFalse(self.api.inherit)

    def test_pumping_preserves_all_four_levels_and_omits_them_to_disable(self):
        args = dict(twilio_pump_intent='otp', twilio_pump_level='high', twilio_pump_low='IN, GB',
                    twilio_pump_medium='DE', twilio_pump_high='US', twilio_pump_disabled='CA')
        with self.assertRaisesRegex(ValidationError, 'only one'):
            self.review('pump', 'on', **dict(args, twilio_pump_high='IN'))
        plan = self.review('pump', 'on', **args)
        self.assertIn('disabled for CA', plan.twilio_protection_preview)
        plan.action_twilio_apply_protection()
        self.assertEqual(self.api.pump['country_specific_protection_level'],
                         {'low': ['GB', 'IN'], 'high': ['US'], 'medium': ['DE'], 'disabled': ['CA']})
        self.assertFalse(self.review('pump', 'on').twilio_protection_revision)
        self.review('pump', 'off').action_twilio_apply_protection()
        self.assertEqual(self.api.changes[-1], ('POST', PUMP, {'ProtectionMode': 'disabled'}))

    def test_global_safe_list_one_target_and_no_consent_override(self):
        rec = self.model.create({'recipient': NUMBER, 'sender': SERVICE, 'next_reference': 'case 400'})
        rec.action_opt_out()
        for phone in (NUMBER, '+12025550xxx'):
            plan = self.review('safe', 'on', twilio_protection_address=phone)
            if phone.endswith('xxx'):
                self.assertIn('1,000', plan.twilio_protection_preview)
            plan.action_twilio_apply_protection()
            self.assertIn(phone, self.api.safe)
            self.assertFalse(self.review('safe').twilio_protection_revision)
            with self.assertRaisesRegex(ValidationError, 'opted out'):
                self.send()
            self.review('safe', 'off').action_twilio_apply_protection()
            self.assertNotIn(phone, self.api.safe)
            self.assertEqual(self.api.calls[-1][3], {'PhoneNumber': phone})
        self.api.failure = SAFE
        with self.assertRaises(UserError) as error:
            self.review('safe', 'on')
        self.assertNotIn('sensitive', str(error.exception))
        self.assertFalse(self.api.sent)

    def test_unknown_country_and_prefix_and_wrong_region(self):
        for kind, args in [('safe', {'twilio_protection_address': '+12xxx'}),
                           ('geo', {'twilio_protection_country': '0X'})]:
            with self.assertRaises(ValidationError):
                self.review(kind, 'on', **args)
        with self.assertRaises(AccessError):
            self.panel.with_user(self.operator).action_twilio_review_protection()
        with patch('odoo.addons.connect_twilio.models.twilio_api.region', return_value='ie1'):
            with self.assertRaisesRegex(ValidationError, 'US1'):
                self.review('inherit')
        self.assertFalse(self.api.changes)

    def test_apply_deactivations_to_known_numbers_only(self):
        rec = self.model.create({'recipient': NUMBER, 'sender': SERVICE, 'next_reference': 'case 100'})
        rec.action_opt_in()
        day = fields.Datetime.now().date() - timedelta(days=2)
        with patch('odoo.addons.connect_twilio.models.messaging_protection.requests.Session.get') as get:
            stream = get.return_value.__enter__.return_value
            stream.status_code = 200
            stream.iter_content.return_value = [b'202555', b'0144\r\n+12025550199\n12025550144']
            plan = self.review('report', twilio_protection_date=day)
            self.assertEqual(self.api.calls[-1][3], {'Date': day.isoformat()})
            self.assertIn('1 known', plan.twilio_protection_preview)
            self.assertNotIn('private', plan.twilio_protection_preview)
            self.assertEqual(rec.decision, 'opt-in')
            stream.iter_content.return_value = [b'2025550199\n']
            with self.assertRaisesRegex(UserError, 'changed'):
                plan.action_twilio_apply_protection()
            stream.iter_content.return_value = [b'2025550144\n']
            plan.action_twilio_apply_protection()
            self.assertFalse(get.call_args.kwargs['allow_redirects'])
            self.assertNotIn('auth', get.call_args.kwargs)
            self.assertEqual(rec.decision, 'deactivated')
            self.assertEqual(self.model._reason(ACCOUNT, 'us1', NUMBER, False, PHONE), DEACTIVATED)
            self.assertFalse(self.model.search_count([('recipient', '=', '+12025550199')]))
            self.assertFalse(self.review('report').twilio_protection_revision)
            with self.assertRaisesRegex(ValidationError, 'deactivated'):
                self.send()
            self.assertFalse(self.api.changes)

    def test_report_rejects_bad_sources_and_partial_input(self):
        with patch('odoo.addons.connect_twilio.models.messaging_protection.requests.Session.get') as get:
            self.api.report_code = 302
            with self.assertRaisesRegex(UserError, 'signed deactivation'):
                self.review('report', twilio_protection_date=fields.Datetime.now().date() - timedelta(days=1))
            for url in ('https://example.org/a?private', 'http://127.0.0.1/', SIGNED.replace('.com/', '.com.bad/')):
                with self.assertRaises(UserError):
                    read_report(url)
            self.assertFalse(get.called)
            stream = get.return_value.__enter__.return_value
            stream.status_code = 302
            with self.assertRaises(UserError):
                read_report(SIGNED)
            stream.status_code = 200
            stream.iter_content.return_value = [b'12345']
            with patch('odoo.addons.connect_twilio.models.messaging_protection.REPORT_LIMIT', 3):
                with self.assertRaises(UserError):
                    read_report(SIGNED)
        with self.assertRaises(UserError):
            matching_numbers('2025550144\n<html>', {NUMBER})

    def test_quiet_hours_by_use_case_and_zip_does_not_grant_consent(self):
        when = fields.Datetime.now() + timedelta(days=1)
        rec = self.model.create({'recipient': NUMBER, 'sender': SERVICE, 'next_reference': 'case 77',
                                 'quiet_channel': 'RCS', 'quiet_at': when, 'quiet_use': 'MARKETING',
                                 'country_code': 'US', 'zip_code': '10001-0001'})
        rec.action_opt_out()
        self.api.quiet['sendingWindow'] = {'startAt': '2099-04-15T16:00:00Z', 'endAt': '2099-04-16T00:00:00Z'}
        with self.assertRaises(AccessError):
            rec.with_user(self.operator).action_check_quiet_hours()
        rec.action_check_quiet_hours()
        self.assertEqual(self.api.changes[-1], ('POST', QUIET, {
            'to': NUMBER, 'signals': ['QUIET_HOURS'], 'countryIsoCode': 'US', 'channel': 'RCS',
            'useCase': 'MARKETING', 'zipCode': '10001-0001', 'sendAt': when.isoformat() + 'Z'}))
        self.assertIn('2099-04-15', rec.quiet_result)
        rec.quiet_channel = 'CALL'
        self.assertFalse(rec.quiet_result)
        self.assertTrue(rec.local_hold)
        with self.assertRaisesRegex(ValidationError, 'opted out'):
            self.send()

    def test_automatic_quiet_hours_fail_closed_at_the_selected_time(self):
        self.panel.twilio_quiet_rule = 'NOTIFICATIONS'
        when = fields.Datetime.now() + timedelta(days=1)
        self.api.quiet.update(isActive=True, reason='STATE_QUIET_HOURS')
        with self.assertRaisesRegex(ValidationError, 'quiet hours apply'):
            self.send(twilio_send_at=when)
        self.assertEqual(self.api.changes[-1][2]['sendAt'], when.isoformat() + 'Z')
        self.assertNotIn('body', self.api.changes[-1][2])
        self.api.quiet['isActive'] = False
        with self.assertRaisesRegex(ValidationError, 'could not verify'):
            self.send()
        self.api.failure = QUIET
        with self.assertRaisesRegex(ValidationError, 'could not verify'):
            self.send()
        self.assertFalse(self.api.sent)
        self.api.failure = None
        self.panel.twilio_quiet_rule = 'body'
        self.api.quiet.update(isActive=False, reason='EXEMPT_USE_CASE')
        self.assertTrue(self.send().message_sid)
        self.assertEqual(self.api.changes[-2][2]['body'], 'Opening hours')
        self.assertNotIn('useCase', self.api.changes[-2][2])
