"""Bundle names differ between Odoo series, and an unknown name fails silently."""
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install', 'connect_freeswitch')
class TestAssets(TransactionCase):

    def _files(self, bundle):
        files, _nodes = self.env['ir.qweb']._get_asset_content(bundle)
        return [item['url'] for item in files if item['url'].startswith('/connect_freeswitch/')]

    def test_dark_styles_only_reach_the_dark_backend(self):
        dark = '/connect_freeswitch/static/src/css/phone_systray.dark.css'
        light = self._files('web.assets_backend')
        self.assertIn('/connect_freeswitch/static/src/css/phone_systray.css', light)
        self.assertNotIn(dark, light)
        # The overrides must follow the light styles they replace.
        self.assertEqual(self._files('web.dark_mode_assets_backend'), light + [dark])
