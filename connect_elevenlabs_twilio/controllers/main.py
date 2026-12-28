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

    @http.route('/connect_elevenlabs/agent_call/<int:agent_id>', methods=['POST'], type='http', auth='public',
                csrf=False)
    def agent_call_webhook(self, agent_id, **kw):
        """Connect a click-to-call leg to the agent now that Twilio reports its call ID."""
        if not ConnectTwilioController.check_signature():
            return ConnectTwilioController._reject()
        data = http.request.httprequest.form.to_dict()
        env = http.request.env(user=http.request.env.ref('connect.user_connect_webhook').id)
        # Routing reads agent and carrier settings that the webhook user cannot.
        agent = env['connect.elevenlabs_agent'].sudo().browse(agent_id).exists()
        if not agent or not data.get('CallSid'):
            return http.request.not_found()
        env['connect.call'].on_call_status(data)
        return http.request.make_response(str(agent.render(data)), headers=[('Content-Type', 'text/xml')])
