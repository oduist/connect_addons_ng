from unittest.mock import patch

from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestConnectLicenseBanner(TransactionCase):

    def test_mobile_status_keeps_the_same_warning_and_days(self):
        license_model = self.env['oduist.license'].with_context(lang='en_US')
        for status, days, level, short in (
            ('trial_active', 30, 'info', 'Trial · 30 d'),
            ('trial_active', 7, 'warning', 'Trial · 7 d'),
            ('trial_expired', 0, 'danger', 'Trial expired'),
            ('demo', 0, 'warning', 'Demo'),
        ):
            with self.subTest(status=status, days=days), patch.object(
                    type(license_model), 'get_license_status', return_value={'status': status, 'days_left': days}):
                result = license_model.get_oduist_license_banner()
                self.assertEqual(result['compact_message'], short)
                self.assertEqual(result['status'], status)
                self.assertEqual(result['type'], level)
                self.assertIn(result['module_name'].replace('_', ' ').title(), result['message'])
                if status == 'trial_active':
                    self.assertIn('%s days remaining' % days, result['message'])
