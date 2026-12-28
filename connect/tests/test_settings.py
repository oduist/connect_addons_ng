from unittest.mock import patch

from odoo.exceptions import AccessError, ValidationError
from odoo.service.model import get_public_method
from odoo.tests import tagged

from .common import ConnectTestCommon


@tagged('at_install', '-post_install')
class TestSettings(ConnectTestCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].search([])
        if not cls.settings:
            cls.settings = cls.env['connect.settings'].sudo().with_context(
                no_constrains=True).create({})

    def test_singleton_get_param(self):
        """Test get_param returns the value."""
        self.settings.debug_mode = True
        result = self.env['connect.settings'].get_param('debug_mode')
        self.assertTrue(result)

    def test_singleton_set_param(self):
        """Test set_param updates the value."""
        self.env['connect.settings'].set_param('debug_mode', True)
        self.assertTrue(self.settings.debug_mode)

    def test_name_compute(self):
        """Test name computes to General Settings."""
        self.assertEqual(self.settings.name, 'General Settings')

    def test_default_summary_prompt(self):
        """Test default summary prompt is set."""
        self.assertTrue(self.settings.summary_prompt)

    def test_default_number_search_operation(self):
        """Test default number_search_operation is =."""
        self.assertEqual(self.settings.number_search_operation, '=')

    def test_default_proxy_recordings(self):
        """Test default proxy_recordings is True."""
        self.assertTrue(self.settings.proxy_recordings)

    def test_default_transcript_provider(self):
        """Test default transcript_provider is openai."""
        self.assertEqual(self.settings.transcript_provider, 'openai')

    def test_recording_deletion_after_transcription_is_opt_in(self):
        """Audio retention remains enabled unless an admin opts out."""
        self.assertFalse(self.settings.delete_recording_after_transcription)

    def test_default_openai_summary_model(self):
        """Test GPT-5.4 mini is the default summary model."""
        self.assertEqual(self.settings.openai_summary_model, 'gpt-5.4-mini')

    def test_open_settings_form(self):
        """Test open_settings_form returns action window."""
        result = self.settings.open_settings_form()
        self.assertEqual(result['type'], 'ir.actions.act_window')
        self.assertEqual(result['res_model'], 'connect.settings')
        self.assertEqual(result['res_id'], self.settings.id)

    def test_check_api_url_http(self):
        """Test check_api_url warns on HTTP."""
        self.env['ir.config_parameter'].sudo().set_param(
            'connect.api_url', 'http://example.com')
        message = self.settings.check_api_url()
        self.assertIn('HTTPS', message)

    def test_check_api_url_localhost(self):
        """Test check_api_url warns on localhost."""
        self.env['ir.config_parameter'].sudo().set_param(
            'connect.api_url', 'https://localhost:8069')
        message = self.settings.check_api_url()
        self.assertIn('Localhost', message)

    def test_check_api_url_valid(self):
        """Test check_api_url returns None for valid URL."""
        self.env['ir.config_parameter'].sudo().set_param(
            'connect.api_url', 'https://api.example.com')
        message = self.settings.check_api_url()
        self.assertIsNone(message)

    def test_write_protected_fields(self):
        """Test writing display_openai_api_key copies to real field."""
        self.settings.write({'display_openai_api_key': 'sk-test-123'})
        self.assertEqual(self.settings.openai_api_key, 'sk-test-123')
        self.assertEqual(self.settings.display_openai_api_key, '***********')

    def test_clearing_display_removes_secret(self):
        self.settings.write({'display_openai_api_key': 'sk-test-123'})
        self.settings.write({'display_openai_api_key': False})
        self.assertFalse(self.settings.openai_api_key)
        self.assertFalse(self.settings.display_openai_api_key)

    def test_placeholder_does_not_replace_secret(self):
        self.settings.write({'display_openai_api_key': 'sk-test-123'})
        self.settings.write({'display_openai_api_key': '***********'})
        self.assertEqual(self.settings.openai_api_key, 'sk-test-123')

    def test_create_masks_secret(self):
        record = self.env['connect.settings'].create({'display_openai_api_key': 'sk-new'})
        self.assertEqual(record.openai_api_key, 'sk-new')
        self.assertEqual(record.display_openai_api_key, '******')

    def test_first_key_keeps_explicit_transcription_choice(self):
        self.settings.write({'openai_api_key': False, 'transcript_calls': False})
        vals = {'display_openai_api_key': 'sk-test-123', 'transcript_calls': False}
        self.settings.write(vals)
        self.assertFalse(self.settings.transcript_calls)

    def test_transcription_toggle_requires_key_only_when_enabled(self):
        self.settings.write({'openai_api_key': False, 'display_openai_api_key': False})
        self.settings.transcript_provider = 'openai'
        self.settings.transcript_calls = False
        self.settings._require_openai_key()
        self.settings.transcript_calls = True
        with self.assertRaises(ValidationError):
            self.settings._require_openai_key()

    def test_check_api_url_missing(self):
        self.env['ir.config_parameter'].sudo().set_param('connect.api_url', False)
        self.settings.invalidate_recordset(['api_url'])
        self.assertIn('not set', self.settings.check_api_url())

    def test_connect_notify(self):
        """Test connect_notify sends bus notification."""
        result = self.env['connect.settings'].connect_notify(
            'Test message', title='Test')
        self.assertTrue(result)

    def test_connect_notify_removes_scripts(self):
        """Browsers render the message as HTML and any user can send one."""
        for model in ('connect.settings', 'res.users'):
            for message in ('<img src="x" onerror="alert(1)">Hi', ['<img src=x onerror=alert(1)>']):
                with self.subTest(model=model, message=message), patch.object(
                        type(self.env['bus.bus']), '_sendone') as send:
                    self.env[model].with_user(self.portal_user).connect_notify(
                        message, notify_uid=self.admin_user.id)
                    self.assertNotIn('onerror', send.call_args.args[-1]['message'])

    def test_connect_notify_keeps_escaped_text(self):
        with patch.object(type(self.env['bus.bus']), '_sendone') as send:
            self.env['connect.settings'].connect_notify('A &lt;b&gt; failed')
        self.assertEqual(send.call_args.args[-1]['message'], 'A &lt;b&gt; failed')

    def test_media_credentials_are_not_available_over_rpc(self):
        """The core marker also protects the overrides of the providers."""
        with self.assertRaises(AccessError):
            get_public_method(self.settings, 'get_media_auth')

    def test_invalid_call_duration_limit_uses_default(self):
        self.env['ir.config_parameter'].sudo().set_param('connect.call_duration_limit', '2h')
        self.settings.invalidate_recordset(['call_duration_limit'])
        self.assertEqual(self.settings.call_duration_limit, 7200)

    def test_reformat_numbers_writes_only_changed_contacts(self):
        self.partner.write({'country_id': self.env.ref('base.us').id, 'phone': '(555) 123-4567'})
        written = []
        Partner = type(self.env['res.partner'])
        original = Partner.write

        def write(records, vals):
            written.extend(records.ids)
            return original(records, vals)

        with patch.object(Partner, 'write', write):
            self.settings.reformat_numbers_button()
        self.assertEqual(self.partner.phone, '+15551234567')
        self.assertIn(self.partner.id, written)
        self.assertNotIn(self.partner2.id, written)

    def test_action_open_system_parameters(self):
        """Test action_open_system_parameters returns action."""
        result = self.settings.action_open_system_parameters()
        self.assertEqual(result['type'], 'ir.actions.act_window')
        self.assertEqual(result['res_model'], 'ir.config_parameter')

    # def test_set_default_admin_and_company(self):
    #     """Test set_default_admin_and_company fills admin fields."""
    #     self.settings.with_user(self.admin_user).set_default_admin_and_company()
    #     self.assertTrue(self.settings.admin_name)
