from odoo import http
from odoo.addons.connect_elevenlabs.controllers.main import ConnectElevenlabsController


class ElevenLabsTransfer(http.Controller):
    @http.route('/connect_elevenlabs/transfer', methods=['POST'], type='http', auth='public', csrf=False)
    def transfer_webhook(self):
        data = ConnectElevenlabsController._tool_payload()
        agent = http.request.env['connect.elevenlabs_agent'].with_user(
            http.request.env.ref("connect.user_connect_webhook")).sudo()
        return agent.transfer(channel_sid=data.get('channel_sid'), exten=data.get('exten'))
