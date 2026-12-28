import logging
from urllib.parse import urlencode, urljoin

from jinja2.exceptions import TemplateError

from odoo import api, fields, models
from odoo.addons.connect.models.channel import CALL_END_STATUSES
from odoo.addons.connect_twilio.models.twilio_api import request as twilio_request
from odoo.exceptions import AccessError, UserError, ValidationError
from twilio.twiml.voice_response import Dial, VoiceResponse

TWILIO_SIP_SIGNALING_IPS = (
    "54.172.60.0/23",
    "54.244.51.0/24",
    "54.171.127.192/30",
    "35.156.191.128/25",
    "35.162.40.0/23",
    "54.65.63.192/26",
    "54.169.127.128/26",
    "54.252.254.64/26",
    "177.71.206.192/26",
)

logger = logging.getLogger(__name__)

# Twilio abandons a voice webhook after 15 seconds. Connecting may take half
# of this limit and the answer the rest, which leaves room for the reply.
REGISTER_TIMEOUT = 8
UNAVAILABLE = "The assistant is unavailable. Please try again later."


class ElevenLabsAgent(models.Model):
    _inherit = "connect.elevenlabs_agent"

    exten = fields.Many2one("connect.twilio.exten", ondelete="set null", readonly=True, copy=False)
    exten_number = fields.Char(related="exten.number")
    el_inbound_allowed_ips = fields.Text(default="\n".join(TWILIO_SIP_SIGNALING_IPS))

    twilio_ingress = fields.Selection([("sip", "SIP"), ("register", "Register call")],
                                      default="sip", required=True, string="Twilio ingress")

    def _transfer_instructions(self):
        return "\n\nCALL TRANSFER INFORMATION\n- Available extensions: {{available_extensions}}"

    @api.model
    def _manager_extension(self, user):
        extension = user.connect_user[:1].twilio_exten
        # The transfer tool accepts digits only.
        return extension.number if extension.is_published and (extension.number or "").isdigit() else False

    @api.model
    def _published_directory(self):
        dyn = super()._published_directory()
        users = self.env["connect.user"].sudo().search([])
        # The transfer tool accepts digits only and needs a destination.
        published_extens = self.env["connect.twilio.exten"].sudo().search(
            [("is_published", "=", True)]).filtered(lambda e: e.number.isdigit() and e.dst)
        dyn["users_directory"] = ", ".join(
            "{} <{}>".format(u.user.name, u.twilio_exten.number)
            for u in users if u.user and u.twilio_exten in published_extens
        )

        if published_extens:
            dyn["available_extensions"] = ", ".join(
                '<{}> "{}"'.format(e.number, e.dst.display_name)
                for e in published_extens
            )

        return dyn

    def create_extension(self):
        self.ensure_one()
        return self.env["connect.twilio.exten"].create_extension(self, "connect.elevenlabs_agent")

    def render(self, request=None, params=None):
        """Return TwiML to route the call to this agent via ElevenLabs SIP ingress.

        Each agent owns its own SIP identifier, even behind an IVR or DID.
        """
        self.ensure_one()
        request = request or {}
        # Tag the existing connect.call so the agent shows up immediately on form.
        call_ref = ""
        call_sid = request.get("CallSid")
        if call_sid and (self.env.su or self.env.user.has_group("connect.group_webhook")):
            channel = self.env["connect.channel"].sudo().search(
                [("sid", "=", call_sid)], limit=1)
            if channel and channel.call:
                call_ref = str(channel.call.id)
                if not channel.call.elevenlabs_agent:
                    channel.call.sudo().elevenlabs_agent = self.id
                if channel.status not in CALL_END_STATUSES and channel.call.status in CALL_END_STATUSES:
                    # A colleague's leg ended before the caller reached the agent, for example
                    # after a forward. Tools and context accept only a live call.
                    channel.call.sudo().status = 'in-progress'
        identifier = self.agent_uid
        if not identifier:
            response = VoiceResponse()
            response.say("ElevenLabs agent is not configured.")
            return response
        if request and not call_sid:
            # Click-to-call renders the extension before Twilio creates the phone leg.
            # Twilio requests the route again with the call ID once the leg is answered.
            settings = self.env["connect.settings"].sudo()
            response = VoiceResponse()
            response.redirect(urljoin(settings.get_param("api_url"), "connect_elevenlabs/agent_call/{}#e={}".format(
                self.id, settings.get_param("twilio_edge"))), method="POST")
            return response
        if self.twilio_ingress == "register":
            if not call_ref:
                raise AccessError("Twilio registration requires an authenticated phone leg.")
            data = self.sudo().build_initiation_payload(
                caller=channel.call.caller, called=channel.call.called, agent_uid=identifier,
                call_sid=call_sid, call_ref=call_ref, parent_sid=call_sid)
            try:
                raw = self.env["connect.settings"].sudo()._elevenlabs_api().request(
                    "register_twilio_call", body={
                        "agent_id": identifier, "from_number": channel.call.caller,
                        "to_number": channel.call.called, "direction": "inbound",
                        "conversation_initiation_client_data": data,
                    }, binary=True, timeout=REGISTER_TIMEOUT)
                twiml = raw.decode("utf-8")
            except (ValidationError, UnicodeDecodeError) as error:
                # An unhandled error here plays Twilio's application error to the caller.
                logger.warning("Call registration failed (%s)", type(error).__name__)
                twiml = ""
            if not twiml.strip():
                response = VoiceResponse()
                response.say(UNAVAILABLE)
                return response
            return twiml
        target_url = "sip:{}@sip.rtc.elevenlabs.io:5060;transport=tcp".format(identifier)
        # Hand the connect.call id to ElevenLabs as a custom SIP header. For SIP
        # trunk inbound EL does NOT call the conversation-initiation webhook, but
        # it does expose custom X- headers as dynamic variables
        # (X-Connect-Call-Ref -> {{sip_connect_call_ref}}). The memory_recall
        # tool reads it back as call_id so the recall controller can resolve the
        # caller's personal memory bank. The parent CallSid EL reports itself is
        # the child SIP leg's, which no connect.channel carries — hence this.
        if call_ref:
            target_url += "?" + urlencode({
                "X-Connect-Call-Ref": call_ref,
                "X-Connect-Channel-Sid": call_sid,
            })
        response = VoiceResponse()
        settings = self.env["connect.settings"].sudo()
        dial = Dial(callerId=self._resolve_caller_id(request), action=urljoin(
            settings.get_param("api_url"),
            "connect_elevenlabs/dial_result#e={}".format(settings.get_param("twilio_edge"))))
        dial.sip(target_url)
        response.append(dial)
        return response

    def _resolve_caller_id(self, request):
        """Pick a Twilio-acceptable callerId for the Dial->Sip.

        Twilio rejects non-E.164 chars on SIP Dial (error 13247), so reject
        SIP-client URIs and fall back to a real DID.
        """
        self.ensure_one()
        # Twilio reports the calling extension 101 as +101 in a menu.
        caller = self.env["connect.channel"]._twilio_strip_exten_plus((request or {}).get("Caller") or "")
        if caller.startswith("+") and caller[1:].isdigit():
            return caller
        return self.env["connect.twilio.outgoing_callerid"].sudo()._active().number or "anonymous"

    @api.model
    def transfer(self, channel_sid=None, exten=None):
        if not self.env.su:
            raise AccessError('Transfers require an authenticated webhook.')
        if not isinstance(channel_sid, str) or not channel_sid or not exten:
            return "Not all parameters passed. You must provide channel_sid and exten (only digits)"
        if not str(exten).strip().isdigit():
            return "Wrong extension format. Only digits, e.g. 101"
        self = self.sudo()
        channel = self.env["connect.channel"].search(
            [("sid", "=", channel_sid), ("call.elevenlabs_agent", "!=", False)], limit=1)
        if not channel or not channel.call._elevenlabs_tool_call({
                'channel_sid': channel_sid, 'call_id': channel.call.id}):
            return "The agent call was not found."
        exten_rec = self.env["connect.twilio.exten"].search(
            [("number", "=", str(exten).strip()), ("is_published", "=", True)], limit=1
        )
        if not exten_rec.dst:
            return "Extension unavailable. Choose a published extension."
        try:
            with self.env.cr.savepoint():
                client = self.env["connect.settings"].get_client()
                twiml = exten_rec.render(
                    {
                        "Caller": channel.caller,
                        "Called": channel.called,
                        "CallSid": channel.sid,
                    }
                )
                twilio_request("call transfer", client.calls(channel_sid).update, twiml=str(twiml))
        except (UserError, TemplateError) as error:
            # A broken TwiML template must not leave the agent without an answer.
            logger.warning("Agent transfer failed (%s)", type(error).__name__)
            return "The transfer was not confirmed. Apologize and offer to take a message."
        return "Transfer Successful"
