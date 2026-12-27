from unittest.mock import patch

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from .common import TelnyxTestCommon


@tagged('post_install', '-at_install')
class TestPracticePhone(TelnyxTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.employee = cls._create_connect_user(
            'telnyx_practice', telnyx_practice=True, telnyx_domain=cls.domain.id,
            originate_provider='telnyx')
        cls.operator = cls.employee.with_user(cls.employee.user)

    def test_web_phone_fields_keep_automatic_labels(self):
        arch = self.env.ref('connect.view_connect_user_form')._get_combined_arch()
        for name in ('telnyx_practice', 'telnyx_client_enabled', 'telnyx_client_priority',
                     'telnyx_voice_mode', 'telnyx_voice_number'):
            with self.subTest(field=name):
                field, = arch.xpath("//page[@name='telnyx_phone']//field[@name=$name]", name=name)
                # Odoo only generates labels in groups without direct child groups.
                self.assertEqual(field.getparent().tag, 'group')
                self.assertFalse(field.getparent().xpath('./group'))
                self.assertNotEqual(field.get('nolabel'), '1')

    def test_practice_never_issues_a_token_or_calls_the_network(self):
        settings = self.env['connect.settings'].with_user(self.employee.user)
        with patch.object(type(settings), '_get_telnyx_client') as client, \
                patch.object(type(settings), '_telnyx_api_request') as request:
            self.assertEqual(self.operator.get_telnyx_client_token(), {'practice': True, 'token': False})
            self.assertFalse(self.operator.telnyx_call_methods())
            with self.assertRaises(ValidationError):
                settings.originate_call('+12025550180', telnyx_method='client')
            with self.assertRaises(ValidationError):
                self.employee._create_telnyx_credential('client')
            device = self.env['connect.telnyx.device'].create({
                'name': 'Desk', 'employee_id': self.employee.id})
            with self.assertRaises(UserError):
                device._check_employee()
            client.assert_not_called()
            request.assert_not_called()

    def test_practice_cannot_overlap_live_phones(self):
        with self.assertRaises(AccessError):
            self.operator.write({'telnyx_practice': False})
        for field in ('telnyx_client_enabled', 'telnyx_sip_enabled'):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self.employee.write({field: True})
        live = self._create_web_phone_user('practice_live_user')
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            live.write({'telnyx_practice': True})
        self.assertTrue(live.telnyx_client_enabled)
        self.assertFalse(live.telnyx_practice)

    def test_credentials_and_messaging_stay_out_of_practice(self):
        contact = self.env['res.partner'].create({
            'name': 'Training', 'phone': '+12025550182', 'email': 'training@example.test'})
        card = self.operator.telnyx_number_card(contact.phone, contact.id)
        self.assertTrue(card['practice'])
        self.assertFalse(card['mail'])
        self.assertFalse(card['sms'])
        live = self._create_web_phone_user('practice_error_user', telnyx_client_credential_sid='web-issued')
        with patch.object(type(self.env['connect.settings']), '_get_telnyx_client',
                          side_effect=ValueError('private-provisioning-details')):
            data = live.with_user(live.user).get_telnyx_client_token()
        self.assertFalse(data['token'])
        self.assertTrue(data['error'])
        self.assertNotIn('private-provisioning-details', data['error'])

    def test_token_is_bound_to_the_current_browser_identity(self):
        live = self._create_web_phone_user('scope_user', telnyx_client_credential_sid='web-scope')
        operator = live.with_user(live.user)
        with patch.object(type(self.env['connect.settings']), '_get_telnyx_client') as client:
            client.return_value.telephony_credentials.create_token.return_value = 'browser-test'
            result = operator.get_telnyx_client_token()
        self.assertEqual(result['token'], 'browser-test')
        self.assertEqual(result['scope'], operator.telnyx_phone_context()['scope'])
        self.assertNotEqual(result['scope'], self.operator.telnyx_phone_context()['scope'])

    def test_tab_discovery_is_employee_scoped_without_a_token(self):
        second = self._create_web_phone_user('other_browser')
        other = second.with_user(second.user)
        with patch.object(type(second), '_create_telnyx_credential') as provision, \
                patch.object(type(self.env['connect.settings']), '_get_telnyx_client') as client:
            info = self.operator.telnyx_phone_context()
            self.assertTrue(info['practice'])
            self.assertNotEqual(info['scope'], other.telnyx_phone_context()['scope'])
            self.assertEqual(info, self.operator.telnyx_phone_context())
            self.assertEqual(set(other.telnyx_phone_context()), {'scope', 'practice'})
            provision.assert_not_called()
            client.assert_not_called()
        second.telnyx_client_enabled = False
        self.assertFalse(other.telnyx_phone_context())
