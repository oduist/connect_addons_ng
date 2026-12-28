# -*- coding: utf-8 -*-
from ast import literal_eval
from unittest.mock import patch

from lxml import etree

from odoo.exceptions import AccessError, ValidationError
from odoo.models import check_method_name
from odoo.tests import tagged

from odoo.addons.connect_8x8.models.settings import Settings

from .common import EightX8TestCommon


@tagged('post_install', '-at_install')
class TestEightX8Settings(EightX8TestCommon):

    def test_webhook_urls_carry_the_token(self):
        url = self.env['connect.settings']._get_eightx8_webhook_url('voice/action')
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

        with patch.object(Settings, '_eightx8_voice_request', autospec=True,
                          side_effect=voice_api), patch.object(
                Settings, '_eightx8_sms_request', autospec=True,
                side_effect=sms_api):
            settings._eightx8_register_webhooks()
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

        with patch.object(Settings, '_eightx8_voice_request', autospec=True,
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
                self.env['connect.settings']._eightx8_voice_request(
                    'POST', 'callflows', payload={})
        self.assertIn('MakeCall', str(ctx.exception))
        self.assertNotIn('test-api-key', str(ctx.exception))

    def test_api_key_can_be_removed_and_ignores_its_placeholder(self):
        settings = self.env['connect.settings'].sudo().search([], limit=1)
        settings.write({'display_eightx8_api_key': 'secret-key'})
        settings.write({'display_eightx8_api_key': '*' * 10})
        self.assertEqual(settings.eightx8_api_key, 'secret-key')
        settings.write({'display_eightx8_api_key': False})
        self.assertFalse(settings.eightx8_api_key)

    def test_secrets_stay_out_of_reach_of_employees(self):
        employee = self._create_connect_user('eightx8_no_secrets').user
        settings = self.env['connect.settings'].with_user(employee)
        self.assertFalse(settings.get_param('eightx8_voice_action_url'))
        for name in ('_eightx8_api_request', '_eightx8_voice_request',
                     '_eightx8_sms_request', '_get_eightx8_webhook_url'):
            self.assertTrue(callable(getattr(settings, name)))
            with self.assertRaises(AccessError):
                check_method_name(name)
        with self.assertRaises(AccessError):
            self.env['connect.recording'].with_user(
                employee).eightx8_fetch_pending_recordings()
        with self.assertRaises(AccessError):
            settings.eightx8_sync()

    def test_unexpected_number_list_keeps_the_numbers(self):
        number = self.env['connect.8x8.number'].create({
            'phone_number': '+15550000003', 'sid': 'kept'})
        with patch.object(Settings, '_eightx8_voice_request', autospec=True,
                          return_value={}):
            with self.assertRaises(ValidationError):
                self.env['connect.8x8.number'].sync()
        self.assertTrue(number.exists())

    def test_released_number_removes_its_message_configuration(self):
        number = self.env['connect.8x8.number'].create({
            'phone_number': '+15550000004', 'sid': 'released'})
        config = self.env['connect.8x8.message_configuration'].create({
            'number': number.id})
        with patch.object(Settings, '_eightx8_voice_request', autospec=True,
                          return_value={'numbers': []}):
            self.env['connect.8x8.number'].sync()
        self.assertFalse(number.exists())
        self.assertFalse(config.exists())

    def test_sync_keeps_callerid_names_and_moves_the_default(self):
        CallerID = self.env['connect.8x8.outgoing_callerid']
        CallerID.search([]).unlink()
        CallerID.create({
            'number': '+15550000005', 'friendly_name': 'Released',
            'sid': 'released', 'is_default': True})
        kept = CallerID.create({
            'number': '+15550000006', 'friendly_name': 'Head office', 'sid': 'kept'})
        self.assertEqual(kept.name, '+15550000006 "Head office"')
        with patch.object(
                Settings, '_eightx8_voice_request', autospec=True,
                return_value={'numbers': [
                    {'msisdn': '+15550000006', 'referenceId': 'kept'}]}):
            CallerID.sync()
        self.assertEqual(kept.friendly_name, 'Head office')
        self.assertEqual(CallerID.get_default(), kept)

    def test_required_settings_have_a_database_default(self):
        self.env.cr.execute("""
            SELECT count(*) FROM information_schema.columns
             WHERE table_schema = current_schema()
               AND table_name = 'connect_settings' AND column_default IS NOT NULL
               AND column_name IN ('eightx8_system_voice', 'eightx8_bridge_callerid')
        """)
        self.assertEqual(self.env.cr.fetchone()[0], 2)

    def test_script_form_uses_modes_of_the_code_editor(self):
        # In debug mode the form does not open with any other mode.
        view = self.env.ref('connect_8x8.view_connect_8x8_script_form')
        nodes = etree.fromstring(view.arch).findall(".//field[@widget='ace']")
        self.assertEqual(len(nodes), 2)
        for node in nodes:
            self.assertIn(literal_eval(node.get('options'))['mode'],
                          ('js', 'xml', 'qweb', 'scss', 'python'))

    def test_user_form_does_not_require_an_8x8_phone(self):
        view = self.env.ref('connect_8x8.view_connect_user_form_8x8')
        node = etree.fromstring(view.arch).find(
            ".//field[@name='eightx8_phone_number']")
        self.assertIsNotNone(node)
        self.assertFalse(node.get('required') or node.get('attrs'))

    def test_callerid_is_found_by_number_and_name(self):
        CallerID = self.env['connect.8x8.outgoing_callerid']
        record = CallerID.create({
            'number': '+15557778888', 'friendly_name': 'Front desk'})
        for term in ('7778888', 'Front desk'):
            self.assertEqual(
                [res[0] for res in CallerID.name_search(term)], [record.id])
        self.assertNotIn(record, CallerID.search([('name', 'not ilike', 'Front desk')]))
