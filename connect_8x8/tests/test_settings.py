# -*- coding: utf-8 -*-
from unittest.mock import patch

from odoo.tests import tagged

from odoo.addons.connect_8x8.models.settings import Settings

from .common import EightX8TestCommon


@tagged('post_install', '-at_install')
class TestEightX8Settings(EightX8TestCommon):

    def test_webhook_urls_carry_the_token(self):
        url = self.env['connect.settings'].get_eightx8_webhook_url('voice/action')
        self.assertEqual(
            url,
            'https://odoo.example.test/8x8/webhook/voice/action'
            '?token=test-webhook-token')

    def test_register_webhooks_covers_voice_and_sms(self):
        settings = self.env['connect.settings'].sudo()
        settings.set_param('eightx8_sms_subaccount_id', 'sms-sub')
        settings.set_param('eightx8_account_id', 'acct')
        voice, sms = [], []

        def voice_api(_self, method, path, payload=None, **kw):
            voice.append((method, path, payload))
            return {'statusCode': 0}

        def sms_api(_self, method, path, payload=None, **kw):
            sms.append((method, path, payload, kw.get('account_level')))
            return {}

        with patch.object(Settings, 'eightx8_voice_request', autospec=True,
                          side_effect=voice_api), patch.object(
                Settings, 'eightx8_sms_request', autospec=True,
                side_effect=sms_api):
            settings.eightx8_register_webhooks()
        self.assertEqual([p['type'] for _m, _p, p in voice],
                         ['VCA', 'VCS', 'VSS', 'VRU'])
        self.assertTrue(all(path == 'webhooks' for _m, path, _p in voice))
        self.assertEqual(voice[0][2]['httpAuthHeader'],
                         'Bearer test-webhook-token')
        self.assertIn('/8x8/webhook/voice/action?token=', voice[0][2]['url'])
        self.assertEqual(len(sms), 1)
        self.assertTrue(sms[0][3])
        self.assertEqual([w['type'] for w in sms[0][2]], ['MO', 'DR'])
        self.assertEqual(sms[0][2][0]['subAccountId'], 'sms-sub')
        self.assertIn('VCA: registered', settings.get_param('eightx8_webhooks_status'))

    def test_number_sync_creates_and_removes(self):
        numbers = [{'msisdn': '+15550001234', 'referenceId': 'main',
                    'operationalStatus': 'Active', 'countryCode': 'US'},
                   {'msisdn': '15550001235', 'referenceId': 'second',
                    'operationalStatus': 'Active', 'countryCode': 'US'}]
        stale = self.env['connect.8x8.number'].create({
            'phone_number': '+15550000001', 'sid': 'old'})
        manual = self.env['connect.8x8.number'].create({
            'phone_number': '+15550000002'})

        def api(_self, method, path, **kw):
            self.assertEqual(path, 'numbers')
            return {'numbers': numbers, 'statusCode': 0}

        with patch.object(Settings, 'eightx8_voice_request', autospec=True,
                          side_effect=api):
            self.env['connect.8x8.number'].sync()
            self.env['connect.8x8.outgoing_callerid'].sync()
        Number = self.env['connect.8x8.number']
        self.assertEqual(
            set(Number.search([]).mapped('phone_number')),
            {'+15550001234', '+15550001235', '+15550000002'})
        self.assertFalse(stale.exists())
        self.assertTrue(manual.exists())
        self.assertEqual(Number.search(
            [('phone_number', '=', '+15550001234')]).sid, 'main')
        callerids = self.env['connect.8x8.outgoing_callerid'].search([])
        self.assertEqual(set(callerids.mapped('number')),
                         {'+15550001234', '+15550001235'})
        self.assertEqual(len(callerids.filtered('is_default')), 1)

    def test_api_key_is_masked(self):
        settings = self.env['connect.settings'].sudo().search([], limit=1)
        if not settings:
            settings = self.env['connect.settings'].sudo().with_context(
                no_constrains=True).create({})
        settings.write({'display_eightx8_api_key': 'secret-key'})
        self.assertEqual(settings.display_eightx8_api_key, '*' * len('secret-key'))
        self.assertEqual(settings.get_param('eightx8_api_key'), 'secret-key')

    def test_api_request_surfaces_8x8_errors(self):
        class FakeResponse:
            status_code = 422
            content = b'{}'

            def json(self):
                return {'statusCode': -1013,
                        'statusMessage': 'First action should be a MakeCall action'}

        with patch('odoo.addons.connect_8x8.models.settings.requests.request',
                   return_value=FakeResponse()):
            with self.assertRaises(Exception) as ctx:
                self.env['connect.settings'].eightx8_voice_request(
                    'POST', 'callflows', payload={})
        self.assertIn('MakeCall', str(ctx.exception))
        self.assertNotIn('test-api-key', str(ctx.exception))
