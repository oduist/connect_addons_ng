import secrets

import httpx

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.addons.connect.models.settings import PROTECTED_FIELDS

# mod_audio_fork builds the Basic auth header in a 128-byte buffer. A longer
# token does not fit, and the sidecar then rejects every call.
SERVICE_TOKEN_MAX_LEN = 82

for _field in (
    'display_pipecat_service_token',
    'display_deepgram_api_key',
    'display_elevenlabs_api_key',
    'display_anthropic_api_key',
):
    if _field not in PROTECTED_FIELDS:
        PROTECTED_FIELDS.append(_field)


class Settings(models.Model):
    _inherit = 'connect.settings'

    pipecat_sidecar_url = fields.Char(
        string='Pipecat Sidecar URL',
        default='ws://pipecat-agent:7860',
        help='Base WebSocket or HTTP URL of the Pipecat sidecar.',
    )
    pipecat_service_token = fields.Char(
        groups='connect.group_admin',
        default=lambda self: secrets.token_urlsafe(32),
    )
    display_pipecat_service_token = fields.Char(groups='connect.group_admin')
    # connect_livekit declares the Deepgram and ElevenLabs keys too, and
    # connect_elevenlabs the second one. A weaker group here would replace
    # their restriction and expose the key.
    deepgram_api_key = fields.Char(groups='base.group_erp_manager')
    display_deepgram_api_key = fields.Char(groups='connect.group_admin')
    elevenlabs_api_key = fields.Char(groups='base.group_erp_manager')
    display_elevenlabs_api_key = fields.Char(groups='connect.group_admin')
    anthropic_api_key = fields.Char(groups='connect.group_admin')
    display_anthropic_api_key = fields.Char(groups='connect.group_admin')
    pipecat_status = fields.Char(readonly=True)

    def write(self, vals):
        if (not self.env.context.get('skip_protected_fields')
                and vals.get('display_pipecat_service_token')):
            # The sidecar sends its token without surrounding spaces.
            vals = self._drop_masked_secrets(vals)
            token = (vals.get('display_pipecat_service_token') or '').strip()
            if 'display_pipecat_service_token' in vals:
                vals['display_pipecat_service_token'] = token
            self._validate_firewall_secret(
                token,
                label='Pipecat Service Token',
            )
            if len(token) > SERVICE_TOKEN_MAX_LEN:
                raise ValidationError(
                    'Pipecat Service Token must be at most {} characters long.'.format(
                        SERVICE_TOKEN_MAX_LEN))
        return super().write(vals)

    @api.private
    def get_pipecat_ws_url(self):
        base = (self.sudo().get_param('pipecat_sidecar_url') or '').strip()
        if base.startswith('https://'):
            return 'wss://' + base[8:]
        if base.startswith('http://'):
            return 'ws://' + base[7:]
        return base

    @api.private
    def get_pipecat_http_url(self):
        base = (self.sudo().get_param('pipecat_sidecar_url') or '').strip()
        if base.startswith('wss://'):
            return 'https://' + base[6:]
        if base.startswith('ws://'):
            return 'http://' + base[5:]
        return base

    def check_pipecat_status(self):
        self.ensure_one()
        if not self.env.su and not self.env.user.has_group('connect.group_admin'):
            raise AccessError('Connect administrator access is required.')
        url = self.get_pipecat_http_url().rstrip('/')
        token = self.sudo().get_param('pipecat_service_token') or ''
        if not url or not token:
            self.pipecat_status = 'NOT CONFIGURED'
            return False
        try:
            response = httpx.get(
                url + '/health',
                headers={'Authorization': 'Bearer {}'.format(token)},
                timeout=5.0,
            )
            response.raise_for_status()
            data = response.json()
            self.pipecat_status = 'UP ({})'.format(data.get('version', 'unknown'))
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, AttributeError):
            self.pipecat_status = 'DOWN'
            return False
        return True
