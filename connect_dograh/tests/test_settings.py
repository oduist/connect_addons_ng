# -*- coding: utf-8 -*-
"""Tests for the Dograh settings: URL normalization, health check and
service-token validation."""
from unittest.mock import patch

from lxml import etree

from odoo.exceptions import ValidationError
from odoo.tests import tagged

from .common import DograhTestCommon, TEST_TOKEN, make_response


@tagged('post_install', '-at_install', 'connect_dograh')
class TestDograhSettings(DograhTestCommon):

    def _record(self):
        return self.settings.search([], limit=1)

    def test_api_url_normalization(self):
        self.settings.set_param('dograh_api_url', 'dograh.example.com/')
        self.assertEqual(self.settings.get_dograh_api_url(),
                         'https://dograh.example.com')
        self.settings.set_param('dograh_api_url',
                                'http://dograh.local:8000///')
        self.assertEqual(self.settings.get_dograh_api_url(),
                         'http://dograh.local:8000')
        self.settings.set_param('dograh_api_url', False)
        self.assertEqual(self.settings.get_dograh_api_url(), '')

    def test_service_token_default_generated(self):
        token = self.settings.default_get(['dograh_service_token'])['dograh_service_token']
        self.assertTrue(token)
        self.assertGreaterEqual(len(token), 24)
        self.assertNotEqual(token, TEST_TOKEN)
        view = self.env.ref('connect_dograh.connect_settings_form_dograh')
        # The clipboard widgets ignore password, so a plain field shows the mask.
        plain, copy = etree.fromstring(view.arch_db).xpath(
            '//field[@name="dograh_service_token"]')
        self.assertEqual(plain.get('password'), '1')
        self.assertFalse(plain.get('widget'))
        self.assertEqual(copy.get('widget'), 'CopyClipboardButton')
        self.assertEqual(self.settings._fields['dograh_service_token'].groups,
                         'connect.group_admin')

    def test_admin_can_replace_and_revoke_token(self):
        record = self._record()
        for field in ('dograh_service_token', 'display_dograh_service_token'):
            with self.subTest(field=field):
                with self.assertRaises(ValidationError):
                    record.write({field: 'too-short'})
                record.write({field: '  ' + TEST_TOKEN + '  '})
                self.assertEqual(record.dograh_service_token, TEST_TOKEN)
                record.write({field: False})
                self.assertFalse(record.dograh_service_token)
                self.assertFalse(record.display_dograh_service_token)

    def test_mask_does_not_replace_the_token(self):
        record = self._record()
        record.write({'display_dograh_service_token': '*' * 34})
        self.assertEqual(record.dograh_service_token, TEST_TOKEN)

    def test_weak_display_token_rejected(self):
        record = self._record()
        with self.assertRaises(ValidationError):
            record.write({'display_dograh_service_token': 'short'})

    def test_status_up(self):
        record = self._record()
        with patch('odoo.addons.connect_dograh.models.settings'
                   '.requests.get') as get:
            get.return_value = make_response(200, {'version': '1.41.0',
                                                   'status': 'ok'})
            record.check_dograh_status()
        self.assertEqual(record.dograh_status, 'UP 1.41.0')
        args, kwargs = get.call_args
        self.assertEqual(args[0],
                         'https://dograh.example.com/api/v1/health')

    def test_status_down(self):
        record = self._record()
        with patch('odoo.addons.connect_dograh.models.settings'
                   '.requests.get') as get:
            get.side_effect = Exception('boom')
            record.check_dograh_status()
        self.assertEqual(record.dograh_status, 'DOWN')

    def test_status_not_configured(self):
        self.settings.set_param('dograh_api_url', False)
        record = self._record()
        record.check_dograh_status()
        self.assertEqual(record.dograh_status, 'NOT CONFIGURED')
