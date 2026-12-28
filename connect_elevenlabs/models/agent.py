import ipaddress
import json
import re

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import html2plaintext
from odoo.addons.connect import compat

from ..api.client import ProviderError
from .settings import notice


def language_code(locale):
    """Convert an Odoo locale to the language code used by ElevenLabs."""
    if locale == "pt_BR":
        return "pt-br"
    code = re.split("[_@]", locale)[0]
    return "no" if code == "nb" else code


class ElevenlabsAgent(models.Model):
    _name = "connect.elevenlabs_agent"
    _description = "Elevenlabs Agent"

    name = fields.Char(required=True)
    company_id = fields.Many2one("res.company", required=True, default=lambda self: self.env.company,
                                 ondelete="restrict")
    voice = fields.Many2one("connect.elevenlabs_voice", ondelete="restrict")
    first_message = fields.Char(
        default="Hi there! How could I help you today?", translate=True
    )
    prompt = fields.Text()
    prompt_version_ids = fields.One2many(
        "connect.elevenlabs_agent_prompt", "agent", string="Prompt Versions"
    )
    active_prompt_version = fields.Many2one(
        "connect.elevenlabs_agent_prompt",
        string="Prompt Version",
        copy=False,
        domain="[('agent', '=', id)]",
    )
    language = fields.Char(default="en", required=True, help="Language code, for example en, ro or pt-br.")
    additional_languages = fields.Many2many(
        "res.lang", domain=[("active", "=", True)]
    )
    tools = fields.Many2many("connect.elevenlabs_agent_tool")
    temperature = fields.Float(required=True, default=0.0)
    max_tokens = fields.Integer(
        required=True,
        default=-1,
        help="If greater than 0, maximum number of tokens the LLM can predict",
    )
    llm = fields.Char(string="LLM ID", default="gemini-3.5-flash", required=True)
    llm_choice = fields.Many2one("connect.elevenlabs_model", string="Language model",
                                 compute="_compute_llm", inverse="_set_llm")
    llm_warning = fields.Char(compute="_compute_llm")
    fallback_llm = fields.Many2one("connect.elevenlabs_model", string="Backup model")
    turn_eagerness = fields.Selection([
        ("patient", "Patient"), ("normal", "Normal"), ("eager", "Eager"),
    ], default="normal", required=True)
    disable_first_message_interruptions = fields.Boolean()
    enable_dtmf = fields.Boolean(string="Collect keypad input")
    dtmf_timeout = fields.Float(default=2, string="Digit timeout (seconds)")
    text_only = fields.Boolean()
    use_context = fields.Boolean(default=True, string="Include call context in prompt")
    rag_enabled = fields.Boolean(string="Enable retrieval (RAG)")
    zero_retention = fields.Boolean(string="Zero retention")
    published_zero_retention = fields.Boolean(string="Published zero retention", readonly=True, copy=False,
                                              groups="connect.group_admin")
    dictionary_ids = fields.Many2many("connect.elevenlabs_model", string="Pronunciation dictionaries")
    agent_uid = fields.Char(string="Agent ID", copy=False, index=True, readonly=True)
    use_flash = fields.Boolean(default=True)
    output_audio_format = fields.Selection(
        [
            ("ulaw_8000", "ulaw 8000"),
            ("pcm_8000", "PCM 8000"),
            ("pcm_16000", "PCM 16000"),
            ("pcm_22050", "PCM 22050"),
            ("pcm_24000", "PCM 24000"),
            ("pcm_44100", "PCM 44100"),
            ("pcm_48000", "PCM 48000"),
        ],
        required=True,
        default="ulaw_8000",
    )
    user_input_audio_format = fields.Selection(
        [
            ("ulaw_8000", "ulaw 8000"),
            ("pcm_8000", "PCM 8000"),
            ("pcm_16000", "PCM 16000"),
            ("pcm_22050", "PCM 22050"),
            ("pcm_24000", "PCM 24000"),
            ("pcm_44100", "PCM 44100"),
            ("pcm_48000", "PCM 48000"),
        ],
        required=True,
        default="ulaw_8000",
    )
    model = fields.Selection(
        [
            ("eleven_turbo_v2", "Eleven Turbo v2"),
            ("eleven_turbo_v2_5", "Eleven Turbo v2.5"),
            ("eleven_flash_v2", "Eleven Flash v2"),
            ("eleven_flash_v2_5", "Eleven Flash v2.5"),
            ("eleven_multilingual_v2", "Multilingual v2"),
            ("eleven_v3_conversational", "Eleven v3 Conversational"),
            ("eleven_v4", "Eleven v4"),
            ("eleven_v4_turbo", "Eleven v4 Turbo"),
        ],
        required=True,
        string="Speech model",
        default="eleven_v4_turbo",
        help="For Flash and Turbo, use v2 for an English primary language and v2.5 for other languages. "
             "ElevenLabs selects the matching version for additional languages.",
    )
    stability = fields.Float(default=0.5, required=True)
    speed = fields.Float(default=1.0, required=True)
    max_duration_seconds = fields.Integer(default=600, required=True)
    agent_concurrency_limit = fields.Integer(
        default=-1,
        required=True,
        help="The maximum number of concurrent conversations. -1 indicates that there is no maximum",
    )
    daily_limit = fields.Integer(
        default=100000,
        required=True,
        help="The maximum number of conversations per day",
    )
    similarity_boost = fields.Float(default=0.8, required=True)
    turn_timeout = fields.Float(default=7.0, required=True)
    silence_end_call_timeout = fields.Integer(required=True, default=10)
    el_virtual_number_uid = fields.Char(
        string="ElevenLabs Virtual Number ID",
        copy=False,
        readonly=True,
        groups="connect.group_admin",
        help="ElevenLabs phone_number entity ID registered with agent_uid as "
             "identifier — used for SIP routing for DIDs and extensions.",
    )
    el_inbound_allowed_ips = fields.Text(
        string="Inbound Allowed IPs",
        help="Comma- or newline-separated IP/CIDR list ElevenLabs will accept "
             "SIP INVITEs from. "
             "Leave empty only when explicitly allowing all sources.",
    )
    el_allow_any_source = fields.Boolean(string="Allow SIP from any address", copy=False, groups="connect.group_admin")
    template = fields.Many2one("connect.elevenlabs_agent_template", ondelete="set null")
    transfer_to_agent = fields.One2many("connect.elevenlabs_agent_transfer", "agent", copy=True)
    has_transfer_tool = fields.Boolean(compute="_compute_has_transfer_tool")

    @api.model
    def _linked_agent(self, uid):
        if not uid or not isinstance(uid, str):
            return self.browse()
        agents = self.search([('agent_uid', '=', uid)], limit=2)
        if len(agents) > 1:
            raise ValidationError("Multiple agents share an ElevenLabs ID. Detach the duplicate link first.")
        return agents

    @api.constrains('agent_uid')
    def _check_linked_agent(self):
        for rec in self:
            if rec.agent_uid:
                rec.sudo()._linked_agent(rec.agent_uid)

    def _history_disabled(self):
        self.ensure_one()
        return self.zero_retention or self.published_zero_retention

    @api.depends("tools")
    def _compute_has_transfer_tool(self):
        transfer_tool = self.env.ref(
            "connect_elevenlabs.agent_tool_transfer_to_agent", raise_if_not_found=False
        )
        for rec in self:
            rec.has_transfer_tool = transfer_tool in rec.tools if transfer_tool else False

    @api.onchange("active_prompt_version")
    def _onchange_active_prompt_version(self):
        if self.active_prompt_version:
            self.prompt = self.active_prompt_version.prompt

    @api.onchange("template")
    def _onchange_template(self):
        if self.template:
            self.prompt = self.template.system_prompt

    @api.depends("llm")
    def _compute_llm(self):
        catalog = self.env["connect.elevenlabs_model"].search([("kind", "=", "llm")])
        by_id = {model.remote_id: model for model in catalog}
        for agent in self:
            model = by_id.get(agent.llm)
            agent.llm_choice = model
            agent.llm_warning = False
            if model and model.deprecated:
                agent.llm_warning = "Deprecated. Suggested replacement: %s" % (model.replacement or "see catalog")
            elif catalog and (not model or not model.available):
                agent.llm_warning = "The selected model is missing from the current catalog."

    def _set_llm(self):
        for rec in self:
            if rec.llm_choice:
                rec.llm = rec.llm_choice.remote_id

    @api.onchange("llm_choice")
    def _onchange_llm_choice(self):
        self._set_llm()

    def write(self, vals):
        changed = self.filtered(lambda rec: rec.prompt != vals.get("prompt")) if vals.get("prompt") else self.browse()
        for rec in changed:
            if rec.prompt and not rec.prompt_version_ids:
                # Keep the text entered before the first edit.
                rec._add_prompt_version()
        res = super().write(vals)
        for rec in changed:
            # Selecting a version fills in its prompt. Text edited after that is a new version.
            if "active_prompt_version" not in vals or rec.active_prompt_version.prompt != rec.prompt:
                rec.active_prompt_version = rec._add_prompt_version()
        lang = self.env.lang
        if "first_message" in vals and lang != "en_US":
            # Only additional languages have their own greeting. In any other interface
            # language the text is the main one, which is stored and published as en_US.
            # A write without a language does not update an existing en_US translation on Odoo 15.
            for rec in self.filtered(lambda rec: lang not in rec.additional_languages.mapped("code")):
                base = rec.with_context(lang="en_US")
                base.write({"first_message": vals["first_message"]})
                if lang:
                    base._update_greetings({lang: False})
        return res

    def _update_greetings(self, translations):
        """Set the greeting in other languages. False removes it, so that the main one is shown."""
        self.ensure_one()
        # Writing the field in another language would also fill an empty main greeting on Odoo 15.
        # The caller has already written the agent. Its editors cannot change ir.translation.
        terms = self.env["ir.translation"].sudo()
        name = "%s,first_message" % self._name
        source = self.with_context(lang="en_US").first_message or ""
        removed = [lang for lang, text in translations.items() if text is False]
        terms.search([("type", "=", "model"), ("name", "=", name), ("res_id", "=", self.id),
                      ("lang", "in", removed)]).unlink()
        for lang, text in translations.items():
            if text is not False:
                terms._set_ids(name, "model", lang, self.ids, text, source)
        compat.invalidate_recordset(self, ["first_message"])

    def _add_prompt_version(self):
        self.ensure_one()
        return self.env["connect.elevenlabs_agent_prompt"].create({
            "name": "v%s" % (len(self.prompt_version_ids) + 1), "agent": self.id, "prompt": self.prompt,
        })

    @api.constrains("language", "enable_dtmf", "dtmf_timeout")
    def _check_locale(self):
        for rec in self:
            if not re.fullmatch(r"[a-zA-Z]{2,3}(-[a-zA-Z0-9]{2,8})*", rec.language or ""):
                raise ValidationError("Enter a language code such as en or pt-br.")
            if rec.enable_dtmf and not 0.5 <= rec.dtmf_timeout <= 10:
                raise ValidationError("Use a digit timeout from 0.5 to 10 seconds.")

    @api.constrains("temperature")
    def _check_temperature(self):
        for rec in self:
            if not 0 <= rec.temperature <= 1:
                raise ValidationError(
                    "Please enter a temperature value between 0.0 and 1.0."
                )

    @api.constrains("stability")
    def _check_stability(self):
        for rec in self:
            if not 0 <= rec.stability <= 1:
                raise ValidationError(
                    "Please enter a stability value between 0.0 and 1.0."
                )

    @api.constrains("speed")
    def _check_speed(self):
        for rec in self:
            if not 0.7 <= rec.speed <= 1.2:
                raise ValidationError("Please enter a speed value between 0.7 and 1.2.")

    @api.constrains("similarity_boost")
    def _check_similarity_boost(self):
        for rec in self:
            if not 0 <= rec.similarity_boost <= 1:
                raise ValidationError(
                    "Please enter a similarity boost value between 0 and 1."
                )

    def _sip_number(self, client):
        """Return the registered SIP number, or nothing if it was deleted in ElevenLabs."""
        self.ensure_one()
        if not self.el_virtual_number_uid:
            return {}
        try:
            return client.request("get_phone_number_route", {"phone_number_id": self.el_virtual_number_uid})
        except ProviderError as error:
            if error.status_code != 404:
                raise
            return {}

    def action_register_sip(self):
        """Create and assign the SIP identifier together. Never adopt a conflicting number."""
        self.ensure_one()
        settings = self.env["connect.settings"]
        client = self._channel_client()
        try:
            addresses = [str(ipaddress.ip_network(ip.strip(), strict=False))
                         for ip in (self.el_inbound_allowed_ips or "").replace("\n", ",").split(",")
                         if ip.strip()]
        except ValueError:
            raise ValidationError("Provide valid IP addresses or CIDR networks.") from None
        if (not addresses or any(ipaddress.ip_network(addr).prefixlen == 0 for addr in addresses)) and not self.el_allow_any_source:
            raise ValidationError("Set allowed SIP addresses or explicitly allow all sources.")
        inbound = {"allowed_addresses": addresses or None}
        values = {"agent_id": self.agent_uid, "inbound_trunk_config": inbound}
        number = self._sip_number(client)
        if number:
            path = {"phone_number_id": self.el_virtual_number_uid}
            owner = (number.get("assigned_agent") or {}).get("agent_id")
            if (number.get("provider") != "sip_trunk" or number.get("phone_number") != self.agent_uid
                    or number.get("phone_number_id") != self.el_virtual_number_uid
                    or (owner != self.agent_uid and (owner or not settings._elevenlabs_owned("phone", self.el_virtual_number_uid)))):
                raise ValidationError("The SIP identifier does not belong to this agent.")
            current = number.get("inbound_trunk") or {}
            if current.get("has_auth_credentials"):
                raise ValidationError("Manage the authenticated SIP trunk in ElevenLabs to preserve its credentials.")
            for key in ("allowed_numbers", "media_encryption", "remote_domains", "attributes_to_headers", "wait_for_ack"):
                if key in current:
                    inbound[key] = current[key]
            client.request("update_phone_number_route", path, body={"inbound_trunk_config": inbound} if owner else values)
        else:
            settings._elevenlabs_check_conflict(self)
            result = client.request("create_phone_number_route", body=dict(
                values, provider="sip_trunk", phone_number=self.agent_uid, label="Connect " + self.name))
            if not result.get("phone_number_id"):
                raise ValidationError("Check the registered SIP identifier in ElevenLabs before retrying.")
            self.el_virtual_number_uid = result["phone_number_id"]
            settings._elevenlabs_owned("phone", self.el_virtual_number_uid, add=True)
        return notice("SIP routing updated.")

    @api.model
    def _published_directory(self):
        return {"users_directory": "", "available_extensions": ""}

    @api.model
    def _manager_extension(self, user):
        return False

    def _accepts_language_override(self):
        """ElevenLabs rejects a conversation with an override the published agent does not permit."""
        self.ensure_one()
        platform = json.loads(self.sudo().remote_details or "{}").get("platform_settings")
        if platform is None:
            return self.use_context
        overrides = (platform.get("overrides") or {}).get("conversation_config_override") or {}
        return bool((overrides.get("agent") or {}).get("language"))

    @api.model
    def build_initiation_payload(self, caller="", called="", agent_uid="", call_sid="", call_ref="", parent_sid=""):
        """Build the JSON envelope EL expects from the conversation_initiation webhook.

        Looks up the in-flight connect.call and its partner to populate
        dynamic_variables referenced by the agent prompt
        (`{{previous_topics}}`, `{{available_extensions}}`, etc).
        """
        if not self.env.su:
            raise AccessError('Call context requires an authenticated webhook.')
        agent = self._linked_agent(agent_uid)
        call = self.env["connect.call"]
        leg_sid = ""
        if agent_uid and (not agent or agent._history_disabled()):
            return {"type": "conversation_initiation_client_data", "dynamic_variables": {}}
        if call_ref:
            if agent:
                call = call._elevenlabs_tool_call({"call_id": call_ref, "channel_sid": parent_sid})
                if not call or call.elevenlabs_agent != agent:
                    return {"type": "conversation_initiation_client_data", "dynamic_variables": {}}
                leg_sid = parent_sid
            else:
                # Local callers can render a preview without a provider session.
                try:
                    call = call.browse(int(call_ref)).exists()
                except (TypeError, ValueError):
                    call = self.env["connect.call"]
        if not call and call_sid and agent:
            call = call._elevenlabs_existing_call({"agent_id": agent_uid}, call_sid)
            if call and not call._elevenlabs_tool_call({"call_id": call.id, "channel_sid": call_sid}):
                return {"type": "conversation_initiation_client_data", "dynamic_variables": {}}
            leg_sid = call_sid
            if not call and caller and called:
                partner = call._elevenlabs_partner(caller, agent.company_id)
                call = call.create({
                    "caller": caller, "called": called, "direction": "incoming", "status": "in-progress",
                    "partner": partner.id, "elevenlabs_agent": agent.id, "elevenlabs_native": True,
                    "elevenlabs_call_sid": call_sid, "routing_company_id": agent.company_id.id,
                })
        if call and agent and (call.elevenlabs_agent != agent or call.company_id and call.company_id != agent.company_id):
            return {"type": "conversation_initiation_client_data", "dynamic_variables": {}}
        # The SIP leg to EL carries the DID as caller id and the agent ID as the
        # called number. Use both numbers of the resolved call so partner lookup,
        # history and the number variables describe the actual call.
        # Without a number on the call the caller is unknown. The DID is not theirs.
        if call:
            caller = call.caller or ""
            called = call.called or called

        # On an outgoing call the caller number is ours and the contact was called.
        contact = call.called if call.direction == "outgoing" else caller

        partner = call.partner if call else self.env["res.partner"]
        if not partner and contact:
            partner = self.env["connect.call"]._elevenlabs_partner(
                contact, agent.company_id if agent else self.env.company) or partner
            if partner and agent and call.direction in ("incoming", "outgoing"):
                # The agent hears that the contact is known. Its tools read it from the call.
                call.partner = partner
        if not partner and call and call.direction in ("outgoing", "internal"):
            partner = call.caller_user.partner_id

        parent = call.channels.filtered(lambda leg: not leg.parent_sid)[:1] if call else False
        # A colleague can forward the customer's leg of an outgoing call and hang up the first leg.
        channel_sid = leg_sid or (parent.sid if parent else call_sid)
        dyn = {
            "call_id": str(call.id) if call else "",
            "sip_connect_call_ref": str(call.id) if call else "",
            "sip_connect_channel_sid": channel_sid or "",
            "channel_sid": channel_sid or "",
            "caller_number": caller or "",
            "called_number": called or "",
            "partner_name": partner.name or "" if partner else "Not registered",
            "existing_partner": "Yes" if partner else "No",
            "partner_phone": partner.phone or "",
            "partner_id": str(partner.id) if partner else "",
            "partner_tz": partner.tz or "",
            "greeting": partner.name or "Dear customer",
            "previous_conversation_id": "",
            "previous_topics": "",
            "available_extensions": "",
        }
        dyn.update(self._published_directory())
        if caller and called and agent and partner:
            prev = self.env["connect.call"].sudo().search([
                ("elevenlabs_agent", "=", agent.id), ("partner", "=", partner.id),
                ("company_id", "in", [False, agent.company_id.id]), ("caller", "=", caller),
                ("called", "=", called),
                ("elevenlabs_conversation_id", "!=", False),
            ], order="id desc", limit=1)
            if prev:
                dyn["previous_conversation_id"] = prev.elevenlabs_conversation_id or ""
                dyn["previous_topics"] = html2plaintext(prev.elevenlabs_summary or "")

        payload = {
            "type": "conversation_initiation_client_data",
            "dynamic_variables": dyn,
        }
        # Language override if partner has a language preference (EL expects
        # short codes; pt_BR → pt-br is the documented exception).
        if partner and partner.lang and (not agent or agent._accepts_language_override()):
            payload["conversation_config_override"] = {"agent": {"language": language_code(partner.lang)}}
        return payload

    def _build_conversational_config(self):
        placeholders = {
            param.dynamic_variable or param.name: "example"
            for param in self.tools.params if param.value_type == "dynamic_variable"
            and not (param.dynamic_variable or param.name or "").startswith("system__")
        }
        prompt = self._compute_prompt_config()
        for text in (prompt["prompt"], self.first_message or ""):
            for key in re.findall(r"{{\s*([a-zA-Z0-9_-]+)\s*}}", text):
                if not key.startswith("system__"):
                    placeholders.setdefault(key, "example")
        conversation = {"max_duration_seconds": self.max_duration_seconds, "text_only": self.text_only}
        if self.enable_dtmf:
            conversation["dtmf_input_settings"] = {
                "dtmf_input_timeout": self.dtmf_timeout, "hash_terminator": True, "redact_input": True}
        config = {
            "agent": {
                "first_message": self.first_message or "", "language": self.language,
                "disable_first_message_interruptions": self.disable_first_message_interruptions,
                "dynamic_variables": {"dynamic_variable_placeholders": placeholders},
                "prompt": prompt,
            },
            "asr": {"user_input_audio_format": self.user_input_audio_format},
            "conversation": conversation,
            "turn": {
                "turn_timeout": self.turn_timeout, "silence_end_call_timeout": self.silence_end_call_timeout,
                "turn_eagerness": self.turn_eagerness,
            },
        }
        if self.voice:
            config["tts"] = {
                "agent_output_audio_format": self.output_audio_format,
                "similarity_boost": self.similarity_boost, "speed": self.speed, "stability": self.stability,
                "voice_id": self.voice.voice_id, "model_id": self.model,
                "pronunciation_dictionary_locators": self._agent_locators(),
            }
        if self.additional_languages:
            presets = {}
            for lang in sorted(self.additional_languages.filtered("active").mapped("code")):
                greeting = self.with_context(lang=lang).first_message
                presets[language_code(lang)] = {"overrides": {"agent": {"first_message": greeting or ""}}}
            config["language_presets"] = presets
        return config

    def _compute_built_in_tools(self):
        built_in_tools = {}
        for tool in self.tools:
            if tool.tool_type != "system":
                continue

            tool_config = {
                "type": "system",
                "name": tool.name,
                "description": tool.description or "",
                "params": {"system_tool_type": tool.name},
                "disable_interruptions": tool.disable_interruptions,
                "tool_error_handling_mode": "auto",
            }

            if tool.name == "transfer_to_agent":
                transfers = []
                for transfer in self.transfer_to_agent:
                    transfers.append(
                        {
                            "agent_id": transfer.transfer_to_agent.agent_uid,
                            "condition": transfer.condition or "",
                            "enable_transferred_agent_first_message": True,
                        }
                    )
                tool_config["params"]["transfers"] = transfers
            elif tool.name == "voicemail_detection":
                tool_config["params"]["voicemail_message"] = tool.voicemail_message or ""
            elif tool.name == "play_keypad_touch_tone":
                tool_config["params"]["use_out_of_band_dtmf"] = tool.use_out_of_band_dtmf

            built_in_tools[tool.name] = tool_config

        return built_in_tools

    def _transfer_instructions(self):
        return ""

    def _compute_prompt_config(self):
        prompt = self.prompt or ""
        if self.use_context:
            prompt += "\n\nLast conversation summary {{previous_topics}}." + self._transfer_instructions()
        result = {
            "prompt": prompt, "llm": self.llm, "temperature": self.temperature, "max_tokens": self.max_tokens,
            "tool_ids": [t.tool_id for t in self.tools if t.tool_id],
            "built_in_tools": self._compute_built_in_tools(),
            "rag": {"enabled": self.rag_enabled},
        }
        if self.fallback_llm:
            result["backup_llm_config"] = {"preference": "override", "order": [self.fallback_llm.remote_id]}
        return result

    def _build_platform_settings(self):
        result = {
            "call_limits": {"agent_concurrency_limit": self.agent_concurrency_limit, "daily_limit": self.daily_limit},
            "privacy": {"zero_retention_mode": self.zero_retention},
        }
        memory = self._memory_config()
        if memory is not None:
            result["privacy"]["user_memory"] = memory
        if self.use_context:
            result["overrides"] = {
                "conversation_config_override": {"agent": {"language": True}},
                "enable_conversation_initiation_client_data_from_webhook": True,
            }
        return result
