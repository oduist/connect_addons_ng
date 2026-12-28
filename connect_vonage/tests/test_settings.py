# -*- coding: utf-8 -*-
"""connect.settings Vonage extension tests: client assembly, secret
masking, webhook URLs, originate (ADR-149)."""
from unittest.mock import MagicMock, patch

import jwt as pyjwt
from vonage_application import (
    ApplicationData,
    ApplicationUrl,
    Capabilities,
    Privacy,
    Verify,
    VerifyWebhooks,
)

from odoo.exceptions import ValidationError
from odoo.tests import tagged, new_test_user
from odoo.tools import mute_logger

from .common import VonageTestCommon


@tagged('at_install', '-post_install')
class TestVonageSettings(VonageTestCommon):

    def test_get_client(self):
        client = self.settings._vonage_get_client()
        self.assertTrue(client.voice)
        self.assertTrue(client.messages)

    def test_get_client_requires_credentials(self):
        self.settings.set_param('vonage_api_key', False)
        self.settings.set_param('vonage_api_secret', False)
        self.settings.set_param('vonage_application_id', False)
        self.settings.set_param('vonage_private_key', False)
        with self.assertRaises(ValidationError):
            self.settings._vonage_get_client()

    def test_secret_masking(self):
        settings = self.env['connect.settings'].sudo().search([], limit=1)
        settings.write({'display_vonage_api_secret': 'SECRET99'})
        self.assertEqual(settings.vonage_api_secret, 'SECRET99')
        self.assertEqual(
            settings.display_vonage_api_secret, '*' * len('SECRET99'))

    def test_webhook_url(self):
        url = self.settings.get_vonage_webhook_url('event')
        self.assertEqual(url, 'https://odoo.example.com/vonage/webhook/event')

    def test_get_client_token(self):
        connect_user = self._create_connect_user('vonage_tok_user')
        result = self.env['connect.user'].with_user(
            connect_user.user).vonage_get_client_token()
        self.assertTrue(result.get('token'), result)
        claims = pyjwt.decode(
            result['token'], options={'verify_signature': False})
        self.assertEqual(claims['sub'], connect_user.vonage_username)
        self.assertEqual(claims['application_id'], 'app-test-id')
        self.assertIn('/*/sessions/**', claims['acl']['paths'])

    def test_get_client_token_disabled(self):
        connect_user = self._create_connect_user(
            'vonage_tok_user2', vonage_client_enabled=False)
        result = self.env['connect.user'].with_user(
            connect_user.user).vonage_get_client_token()
        self.assertFalse(result.get('token'))

    def test_originate_requires_connect_user(self):
        odoo_user = new_test_user(self.env, login='vonage_no_pbx')
        with patch.object(
            type(self.settings), '_get_originate_provider', return_value='vonage'
        ), self.assertRaises(ValidationError):
            self.settings.originate_call('+15559998888', user=odoo_user)

    def test_originate_call(self):
        connect_user = self._create_connect_user('vonage_orig_user')
        callerid = self.env['connect.vonage.outgoing_callerid'].create({
            'number': '+15550001111',
            'friendly_name': 'Main',
            'callerid_type': 'number',
            'is_default': True,
        })
        connect_user.vonage_outgoing_callerid = callerid
        with patch.object(
            type(self.env['connect.settings']),
            '_vonage_create_call',
            return_value={'uuid': 'leg-orig-1',
                          'conversation_uuid': 'conv-orig-1'},
        ) as mock_create:
            self.settings.originate_call(
                '+15559998888', user=connect_user.user)
        payload = mock_create.call_args[0][0]
        self.assertEqual(
            payload['to'],
            [{'type': 'app', 'user': connect_user.vonage_username}])
        self.assertEqual(payload['from']['number'], '15550001111')
        connect_actions = [
            a for a in payload['ncco'] if a['action'] == 'connect']
        self.assertEqual(
            connect_actions[0]['endpoint'][0]['number'], '15559998888')
        channel = self.env['connect.channel'].search(
            [('sid', '=', 'leg-orig-1')])
        self.assertTrue(channel)
        self.assertEqual(channel.technical_direction, 'outbound-api')
        self.assertEqual(channel.caller_pbx_user, connect_user)
        self.assertEqual(channel.conversation_uuid, 'conv-orig-1')

    def test_originate_internal_call_uses_phone_callerid(self):
        caller = self._create_connect_user('vonage_internal_caller')
        callee = self._create_connect_user('vonage_internal_callee')
        callerid = self.env['connect.vonage.outgoing_callerid'].create({
            'number': '+15550001111',
            'friendly_name': 'Main',
            'callerid_type': 'number',
            'is_default': True,
        })
        caller.vonage_outgoing_callerid = callerid
        exten = self.env['connect.vonage.exten'].create({'number': '801'})
        exten.dst = callee
        with patch.object(
            type(self.env['connect.settings']),
            '_vonage_create_call',
            return_value={'uuid': 'leg-internal-1'},
        ) as mock_create:
            self.settings.originate_call('801', user=caller.user)
        payload = mock_create.call_args[0][0]
        self.assertEqual(payload['from']['number'], '15550001111')

    def test_originate_whatsapp_not_supported(self):
        with self.assertRaises(ValidationError):
            self.settings.originate_call(
                '+15559998888', whatsapp_call=True)

    def test_masked_value_keeps_the_secret(self):
        settings = self.env['connect.settings'].sudo().search([], limit=1)
        settings.write({'display_vonage_api_secret': 'SECRET99'})
        settings.write({'display_vonage_api_secret': '*' * 8})
        self.assertEqual(settings.vonage_api_secret, 'SECRET99')

    def test_emptied_field_removes_the_secret(self):
        settings = self.env['connect.settings'].sudo().search([], limit=1)
        settings.write({'display_vonage_api_secret': 'SECRET99'})
        settings.write({'display_vonage_api_secret': False})
        self.assertFalse(settings.vonage_api_secret)
        self.assertFalse(settings.display_vonage_api_secret)

    def test_create_masks_the_secret(self):
        settings = self.env['connect.settings'].sudo().with_context(
            no_constrains=True).create({'display_vonage_signature_secret': 'SIGN1234'})
        self.assertEqual(settings.vonage_signature_secret, 'SIGN1234')
        self.assertEqual(settings.display_vonage_signature_secret, '*' * 8)

    def test_sync_keeps_settings_of_a_reused_application(self):
        verify = Verify(version='v2', webhooks=VerifyWebhooks(
            status_url=ApplicationUrl(address='https://shop.example.com/verify')))
        with self.mock_vonage_client() as client:
            client.application.get_application.return_value = ApplicationData(
                id='app-test-id', name='Shop', privacy=Privacy(improve_ai=False),
                capabilities=Capabilities(verify=verify))
            self.settings.sync_vonage_application()
            application_id, config = client.application.update_application.call_args.args
        self.assertEqual((application_id, config.name), ('app-test-id', 'Shop'))
        sent = config.model_dump(exclude_none=True)
        self.assertEqual(sent['privacy'], {'improve_ai': False})
        self.assertEqual(sent['capabilities']['verify'], {
            'webhooks': {'status_url': {'address': 'https://shop.example.com/verify'}}})
        self.assertEqual(
            sent['capabilities']['voice']['webhooks']['answer_url']['address'],
            'https://odoo.example.com/vonage/webhook/answer')

    def _originate(self, number, login, **kwargs):
        connect_user = self._create_connect_user(login)
        connect_user.vonage_outgoing_callerid = self.env[
            'connect.vonage.outgoing_callerid'].search(
                [('number', '=', '+15550001111')]) or self.env[
            'connect.vonage.outgoing_callerid'].create({
                'number': '+15550001111', 'friendly_name': 'Main', 'is_default': True})
        with patch.object(
            type(self.settings), '_vonage_create_call', autospec=True,
            return_value={'uuid': 'leg-' + login, 'conversation_uuid': 'conv-' + login},
        ):
            self.settings.originate_call(number, user=connect_user.user, **kwargs)
        return self.env['connect.channel'].search([('sid', '=', 'leg-' + login)]).called

    def test_originate_matches_the_exact_extension(self):
        for number in ('10001', '0100', '100', '0'):
            # A destination has exactly one extension.
            callee = self._create_connect_user('vonage_callee_' + number)
            self.env['connect.vonage.exten'].create({'number': number}).dst = callee
            self.assertEqual(
                self._originate(number, 'vonage_exten_' + number), number)

    def test_originate_refuses_service_codes(self):
        for number in ('*98', '#31#442079460958', '*442079460958',
                       '+442079460958/+441632960000'):
            with self.assertRaises(ValidationError):
                self._originate(number, 'vonage_code' + str(len(number)))
        # Here # marks the extension of a phone number.
        self.assertEqual(
            self._originate('+44 20 7946 0958 #12', 'vonage_ext'), '+442079460958')
        self.assertEqual(
            self._originate('+44 20 7946 0958 (mobile)', 'vonage_label'), '+442079460958')

    def test_originate_national_number(self):
        partner = self.env['res.partner'].create({
            'name': 'British', 'country_id': self.env.ref('base.uk').id})
        self.assertEqual(self._originate(
            '020 7946 0000', 'vonage_national', res_model='res.partner',
            res_id=partner.id), '+442079460000')
        dial = self.settings._vonage_dial_number
        for number in ('00442079460000', '+442079460000', '+4402079460000'):
            self.assertEqual(dial(number, partner), '+442079460000')
        with patch.object(type(partner), '_get_country', autospec=True, return_value=None):
            with self.assertRaises(ValidationError):
                dial('02079460000', partner)

    @mute_logger('odoo.addons.connect_vonage.models.settings')
    def test_originate_shows_api_errors(self):
        connect_user = self._create_connect_user('vonage_api_error')
        self.env['connect.vonage.outgoing_callerid'].create({
            'number': '+15550001111', 'friendly_name': 'Main', 'is_default': True})
        client = MagicMock()
        client.voice.http_client.post.side_effect = RuntimeError('400 response')
        with patch.object(type(self.settings), '_vonage_get_client',
                          autospec=True, return_value=client):
            with self.assertRaisesRegex(ValidationError, '400 response'):
                self.settings.originate_call('+15559998888', user=connect_user.user)

    def _sync_callerids(self):
        self.env['connect.vonage.outgoing_callerid'].sync()

    def test_sync_keeps_manual_callerids_and_names(self):
        CallerID = self.env['connect.vonage.outgoing_callerid']
        self.env['connect.vonage.number'].create({
            'phone_number': '+15550001111', 'friendly_name': '15550001111', 'country': 'US'})
        self._sync_callerids()
        owned = CallerID.search([('number', '=', '+15550001111')])
        owned.friendly_name = 'Sales'
        manual = CallerID.create({'number': '+15550003333', 'friendly_name': 'Office'})
        self._sync_callerids()
        self.assertEqual(owned.friendly_name, 'Sales')
        self.assertTrue(manual.exists())

    def test_callerid_search_by_name(self):
        CallerID = self.env['connect.vonage.outgoing_callerid']
        callerid = CallerID.create({'number': '+15550005555', 'friendly_name': 'Search desk'})
        for value in ('5555', 'search DESK'):
            self.assertIn(callerid, CallerID.search([('name', 'ilike', value)]))
            self.assertNotIn(callerid, CallerID.search([('name', 'not ilike', value)]))
            # The record selector.
            self.assertIn(callerid.id, [row[0] for row in CallerID.name_search(value)])
        self.assertNotIn(callerid.id, [row[0] for row in CallerID.name_search('No such desk')])

    def test_sync_replaces_a_released_default(self):
        CallerID = self.env['connect.vonage.outgoing_callerid']
        CallerID.search([]).unlink()
        Number = self.env['connect.vonage.number']
        released, kept = Number.create([
            {'phone_number': '+15550001111', 'country': 'US'},
            {'phone_number': '+15550004444', 'country': 'US'}])
        self._sync_callerids()
        CallerID.search([('number', '=', released.phone_number)]).is_default = True
        self.env['connect.vonage.message_configuration'].create({'number': released.id})
        released.unlink()
        self._sync_callerids()
        self.assertEqual(
            CallerID.search([('is_default', '=', True)]).number, kept.phone_number)
