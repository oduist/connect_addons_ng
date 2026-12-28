from odoo import http
from odoo.addons.connect_elevenlabs.controllers.main import ConnectElevenlabsController
from odoo.addons.connect_twilio.controllers.twilio_webhooks import ConnectTwilioController
from twilio.twiml.voice_response import VoiceResponse

from ..models.agent import UNAVAILABLE


class ElevenLabsTransfer(http.Controller):
    @http.route('/connect_elevenlabs/transfer', methods=['POST'], type='http', auth='public', csrf=False)
    def transfer_webhook(self):
        data = ConnectElevenlabsController._tool_payload()
        agent = http.request.env['connect.elevenlabs_agent'].with_user(
            http.request.env.ref("connect.user_connect_webhook")).sudo()
        return agent.transfer(channel_sid=data.get('channel_sid'), exten=data.get('exten'))

    @http.route('/connect_elevenlabs/dial_result', methods=['POST'], type='http', auth='public', csrf=False)
    def dial_result_webhook(self, **kw):
        """Tell the caller when ElevenLabs did not accept the SIP call."""
        if not ConnectTwilioController.check_signature():
            return ConnectTwilioController._reject()
        response = VoiceResponse()
        if http.request.httprequest.form.get('DialCallStatus') in ('busy', 'failed', 'no-answer'):
            response.say(UNAVAILABLE)
        response.hangup()
        return http.request.make_response(str(response), headers=[('Content-Type', 'text/xml')])
