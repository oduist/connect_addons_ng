import hmac
import re

import httpx

from odoo import api, models, tools
from odoo.exceptions import AccessError, UserError

DENIED = 'Copilot requires an authorized participant on the same active call.'
OFFLINE = 'Copilot is unavailable or the session has ended.'


class Channel(models.Model):
    _inherit = 'connect.channel'

    @api.model
    def _copilot_settings(self):
        settings = self.env['connect.settings'].sudo().search([], limit=1)
        if (not self.env.user.has_group('connect.group_user') or self.env.user.share
                or not settings.copilot_enabled or not settings.copilot_token
                or self.env.company != settings.copilot_company_id
                or self.env.uid not in settings.copilot_users.ids):
            raise AccessError(DENIED)
        return settings

    @api.model
    def _copilot_request(self, settings, method, key='', payload=None):
        if not settings.copilot_origin or not settings.copilot_token:
            raise UserError(OFFLINE)
        try:
            response = httpx.request(
                method, settings.copilot_origin + '/sessions' + ('/' + key if key else ''),
                headers={'Authorization': 'Bearer ' + settings.copilot_token},
                json=payload, timeout=3, follow_redirects=False)
            response.raise_for_status()
            if method == 'DELETE':
                return
            data = response.json()
            if isinstance(data, dict):
                return data
        except (ValueError, httpx.HTTPError):
            pass
        raise UserError(OFFLINE)

    @api.model
    def _copilot_peer(self, provider, leg):
        raise AccessError(DENIED)

    @api.model
    def _copilot_fork(self, provider, leg, key, url=None):
        raise AccessError(DENIED)

    @api.model
    def _copilot_signature(self, provider, leg, key, peer):
        return tools.hmac(self.sudo().env, 'connect.copilot', (
            self.env.uid, self.env.company.id, provider, leg, key, peer))

    @api.model
    def copilot_start(self, provider, leg, consent=False):
        settings = self._copilot_settings()
        if consent is not True:
            raise AccessError('Confirm consent before starting Copilot.')
        peer = self._copilot_peer(provider, leg)
        data = self._copilot_request(settings, 'POST', payload={
            'leg': self._copilot_signature(provider, leg, '', ''),
            'language': settings.copilot_language, 'prompt': settings.copilot_prompt})
        key, ticket = data.get('key'), data.get('ticket')
        if (not isinstance(key, str) or not re.fullmatch('[0-9a-f]{32}', key)
                or not isinstance(ticket, str) or not re.fullmatch('[A-Za-z0-9_-]{43}', ticket)):
            raise UserError(OFFLINE)
        url = 'wss://' + settings.copilot_origin[8:] + '/media/' + key + '/' + ticket
        try:
            # Recheck after reserving the service, before copying any audio.
            if self._copilot_peer(provider, leg) != peer:
                raise AccessError(DENIED)
            self._copilot_fork(provider, leg, key, url)
        except Exception:
            self._copilot_close(settings, provider, leg, key)
            raise
        return {'key': key, 'signature': self._copilot_signature(provider, leg, key, peer),
                'stop': self._copilot_signature(provider, leg, key, 'stop')}

    @api.model
    def _copilot_close(self, settings, provider, leg, key):
        try:
            self._copilot_request(settings, 'DELETE', key)
        except UserError:
            # If both controls fail, wait for the lease instead of claiming success.
            return self._copilot_fork(provider, leg, key)
        self._copilot_fork(provider, leg, key)
        return True

    @api.model
    def copilot_session(self, provider, leg, handle, stop=False):
        if not isinstance(handle, dict) or not isinstance(handle.get('key'), str):
            raise AccessError(DENIED)
        key = handle['key']
        expected = self._copilot_signature(provider, leg, key, 'stop')
        if not re.fullmatch('[0-9a-f]{32}', key) or not hmac.compare_digest(
                expected.encode(), str(handle.get('stop')).encode()):
            raise AccessError(DENIED)
        settings = self.env['connect.settings'].sudo().search([], limit=1)
        if stop:
            return self._copilot_close(settings, provider, leg, key)
        try:
            settings = self._copilot_settings()
            peer = self._copilot_peer(provider, leg)
            expected = self._copilot_signature(provider, leg, key, peer)
            if not hmac.compare_digest(expected.encode(), str(handle.get('signature')).encode()):
                raise AccessError(DENIED)
            return self._copilot_request(settings, 'GET', key)
        except UserError:
            self._copilot_close(settings, provider, leg, key)
            raise
