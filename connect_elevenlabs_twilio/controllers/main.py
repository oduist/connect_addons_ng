import json

from werkzeug.exceptions import Unauthorized

from odoo import http
from odoo.addons.connect_elevenlabs.controllers.main import ConnectElevenlabsController


class ElevenLabsTransfer(http.Controller):
    @http.route('/connect_elevenlabs/transfer', methods=['POST'], type='http', auth='public', csrf=False)
    def transfer_webhook(self):
        if not ConnectElevenlabsController.check_tool_token():
            raise Unauthorized()
        data = json.loads(http.request.httprequest.get_data(as_text=True))
        agent = http.request.env['connect.elevenlabs_agent'].with_user(
            http.request.env.ref("connect.user_connect_webhook")).sudo()
        res = agent.transfer(**data)
        return res
