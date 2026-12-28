from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
from livekit import api as lk_api

from odoo.exceptions import ValidationError
from odoo.tests import tagged

from ..models.settings import LivekitNotFound
from .common import LivekitTestCommon


@tagged('at_install', '-post_install')
class TestLivekitSettings(LivekitTestCommon):

    def test_api_url_derived_from_ws(self):
        self.settings.sudo().set_param('livekit_api_url', '')
        self.settings.sudo().set_param(
            'livekit_ws_url', 'wss://lk.example.com')
        self.assertEqual(
            self.env['connect.settings']._livekit_api_url(),
            'https://lk.example.com')

    def test_api_url_explicit_wins(self):
        self.settings.sudo().set_param(
            'livekit_api_url', 'https://api.example.com')
        self.assertEqual(
            self.env['connect.settings']._livekit_api_url(),
            'https://api.example.com')

    def test_secret_masked_for_non_manager(self):
        # Write on the actual singleton record: the write() override copies
        # display_* into the real field and masks the display one.
        rec = self.env['connect.settings'].sudo().search([], limit=1)
        rec.write({'display_livekit_api_secret': 'topsecret'})
        self.assertEqual(rec.livekit_api_secret, 'topsecret')
        self.assertEqual(rec.display_livekit_api_secret, '*' * len('topsecret'))

    def test_generate_agent_token(self):
        self.settings.action_generate_livekit_agent_token()
        token = self.settings.sudo().get_param('livekit_agent_token')
        self.assertTrue(token)
        self.assertGreater(len(token), 20)

    def test_create_token_is_jwt(self):
        token = self.env['connect.settings']._livekit_create_token(
            identity='user-1', room_name='meet-abc')
        # JWT: three dot-separated base64url segments.
        self.assertEqual(token.count('.'), 2)

    def test_originate_falls_through_when_not_livekit(self):
        # A user whose originate_provider is not livekit must reach super().
        with patch(
            'odoo.addons.connect.models.settings.Settings.originate_call'
        ) as core_originate:
            with patch.object(
                type(self.env['connect.settings']),
                '_get_originate_provider', return_value='twilio',
            ):
                self.env['connect.settings'].originate_call('+15551234567')
            core_originate.assert_called_once()

    def test_api_errors_are_readable(self):
        method = AsyncMock()
        client = MagicMock(aclose=AsyncMock())
        client.room.list_rooms = method
        with patch('odoo.addons.connect_livekit.models.settings.'
                   'lk_api.LiveKitAPI', return_value=client):
            for error, expected in (
                    (lk_api.TwirpError('not_found', 'gone', status=404),
                     LivekitNotFound),
                    (lk_api.TwirpError('unknown', '', status=401),
                     ValidationError),
                    (aiohttp.ClientError('refused'), ValidationError)):
                method.side_effect = error
                with self.assertRaises(expected):
                    self.settings._livekit_api_call('room.list_rooms')

    def test_sync_reports_only_real_authentication_errors(self):
        for error, authentication in (
                ('LiveKit API error (unknown, HTTP 401): ', True),
                ('LiveKit API error (invalid_argument, HTTP 400): '
                 'conflict for +14015550000', False)):
            with self.mock_api(side_effect=ValidationError(error)):
                with self.assertRaises(ValidationError) as raised:
                    self.settings.livekit_sync()
            self.assertEqual(
                'Check your API key' in str(raised.exception), authentication)

    def test_clearing_masked_field_removes_secret(self):
        rec = self.env['connect.settings'].sudo().search([], limit=1)
        rec.write({'display_deepgram_api_key': 'dg-secret'})
        rec.write({'display_deepgram_api_key': rec.display_deepgram_api_key})
        self.assertEqual(rec.deepgram_api_key, 'dg-secret')
        rec.write({'display_deepgram_api_key': False})
        self.assertFalse(rec.deepgram_api_key)
