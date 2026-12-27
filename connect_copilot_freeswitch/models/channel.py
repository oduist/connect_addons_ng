import re

from odoo import api, models
from odoo.exceptions import AccessError, UserError
from odoo.addons.connect_copilot.models.channel import DENIED

UUID = re.compile('[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')


class Channel(models.Model):
    _inherit = 'connect.channel'

    @api.model
    def _copilot_peer(self, provider, leg):
        if provider != 'freeswitch':
            return super()._copilot_peer(provider, leg)
        employee = self.env.user.connect_user
        if (not isinstance(leg, str) or not UUID.fullmatch(leg) or not employee
                or not employee.active or not employee.webrtc_enabled):
            raise AccessError(DENIED)
        domain = self.env['connect.settings'].sudo().get_param('freeswitch_domain')
        login = employee._get_verto_login()
        if not domain or self._freeswitch_getvar(leg, 'verto_user') != f'{login}@{domain}':
            raise AccessError(DENIED)
        peer = self._freeswitch_getvar(leg, 'bridge_uuid')
        if not UUID.fullmatch(peer) or peer == leg:
            raise AccessError(DENIED)
        return peer

    @api.model
    def _copilot_fork(self, provider, leg, key, url=None):
        if provider != 'freeswitch':
            return super()._copilot_fork(provider, leg, key, url)
        if not isinstance(leg, str) or not UUID.fullmatch(leg):
            raise AccessError(DENIED)
        name = 'copilot_' + key
        args = f'{leg} start {url} stereo 16k {name} {{}} false false 16000' if url else f'{leg} stop {name}'
        result = self.env['connect.settings'].sudo().freeswitch_api('uuid_audio_fork', args)
        success = (result or '').startswith('+OK')
        if url and not success:
            raise UserError('FreeSWITCH could not start the live audio stream.')
        return success


class Settings(models.Model):
    _inherit = 'connect.settings'

    @api.model
    def get_webrtc_config(self):
        config = super().get_webrtc_config()
        if config.get('enabled'):
            try:
                self.env['connect.channel']._copilot_settings()
                config['copilot'] = True
            except AccessError:
                pass
        return config
