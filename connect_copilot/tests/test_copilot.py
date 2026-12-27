from unittest.mock import patch

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user


class TestCopilot(TransactionCase):
    def setUp(self):
        super().setUp()
        self.employee = new_test_user(self.env, login='coach_test', groups='base.group_user,connect.group_user')
        self.channel = self.env['connect.channel'].with_user(self.employee)
        self.settings = self.env['connect.settings'].search([], limit=1)
        self.settings.write({'copilot_enabled': False, 'copilot_users': [(5, 0, 0)]})

    def test_denied_by_default_and_no_provider_fallback(self):
        with self.assertRaises(AccessError):
            self.channel.copilot_start('unknown', 'abc', True)
        self.settings.write({'copilot_company_id': self.env.company.id, 'copilot_enabled': True,
                             'copilot_origin': 'https://coach.example.org',
                             'display_copilot_token': 'a' * 40})
        with self.assertRaises(AccessError):
            self.channel._copilot_settings()
        self.settings.write({'copilot_users': [(4, self.employee.id)]})
        self.assertEqual(self.settings.display_copilot_token, '*' * 40)
        self.assertFalse(self.settings.with_user(self.employee).get_param('copilot_token'))
        with patch.object(type(self.channel), '_copilot_request') as request:
            with self.assertRaises(AccessError):
                self.channel.copilot_start('unknown', 'abc', True)
            request.assert_not_called()

    def test_reject_insecure_service(self):
        with self.assertRaises(ValidationError):
            self.settings.write({'copilot_company_id': self.env.company.id, 'copilot_enabled': True,
                                 'copilot_origin': 'http://example.org/unsafe'})
