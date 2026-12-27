# -*- coding: utf-8 -*-
from odoo import _ as translate
from odoo.addons.connect.compat import check_access
import logging
import re
import secrets
from time import monotonic

from markupsafe import Markup, escape

from odoo import api, fields, models, release
from odoo.exceptions import AccessError, UserError, ValidationError
if release.version_info[0] >= 19:
    from odoo.models import Constraint

from .ai_results import IDENTIFIER
from .settings import (
    DEFAULT_AI_SUMMARY_INSTRUCTIONS, TELNYX_PROVIDER_LABELS)
from .texml_response import Connect, VoiceResponse
from .utils import callback_url, find_partner_matches, has_errors

logger = logging.getLogger(__name__)

# Reports and the directory need the name and extension, while only
# administrators and the routing identity can inspect the configuration.
ASSISTANT_CONFIG = "connect.group_admin,connect.group_webhook"

# Telnyx validates the voice id against the account; this one ships with
# every account and is used when the configured voice is unavailable.
DEFAULT_VOICE = "AWS.Polly.Joanna-Neural"
# Catalog filters the voice selector starts from. They match DEFAULT_VOICE so
# a new assistant already lists a usable set before the catalog is refreshed.
DEFAULT_VOICE_LANGUAGE = "en-US"
DEFAULT_VOICE_PROVIDER = "aws"

# Expressive speech is a Telnyx Ultra feature: other providers have no SSML
# emotion tags, so the switch is only offered for those voices.
EXPRESSIVE_VOICE_PREFIX = "Telnyx.Ultra."

# Dynamic variables of a greeting, which a voice sample must not read out.
VOICE_SAMPLE_PLACEHOLDER_RE = re.compile(r"{{.*?}}|%\(\w+\)s")

# Telnyx publishes a closed list of language hints for voice synthesis.
# https://developers.telnyx.com/api-reference/assistants/create-an-assistant
LANGUAGE_BOOST_SELECTION = [
    ("auto", "Automatic"),
    ("Afrikaans", "Afrikaans"),
    ("Arabic", "Arabic"),
    ("Bulgarian", "Bulgarian"),
    ("Catalan", "Catalan"),
    ("Chinese", "Chinese"),
    ("Chinese,Yue", "Chinese (Cantonese)"),
    ("Croatian", "Croatian"),
    ("Czech", "Czech"),
    ("Danish", "Danish"),
    ("Dutch", "Dutch"),
    ("English", "English"),
    ("Filipino", "Filipino"),
    ("Finnish", "Finnish"),
    ("French", "French"),
    ("German", "German"),
    ("Greek", "Greek"),
    ("Hebrew", "Hebrew"),
    ("Hindi", "Hindi"),
    ("Hungarian", "Hungarian"),
    ("Indonesian", "Indonesian"),
    ("Italian", "Italian"),
    ("Japanese", "Japanese"),
    ("Korean", "Korean"),
    ("Malay", "Malay"),
    ("Norwegian", "Norwegian"),
    ("Nynorsk", "Norwegian Nynorsk"),
    ("Persian", "Persian"),
    ("Polish", "Polish"),
    ("Portuguese", "Portuguese"),
    ("Romanian", "Romanian"),
    ("Russian", "Russian"),
    ("Slovak", "Slovak"),
    ("Slovenian", "Slovenian"),
    ("Spanish", "Spanish"),
    ("Swedish", "Swedish"),
    ("Tamil", "Tamil"),
    ("Thai", "Thai"),
    ("Turkish", "Turkish"),
    ("Ukrainian", "Ukrainian"),
    ("Vietnamese", "Vietnamese"),
]

# Telnyx documents [0.25, 2.0] for Natural voices only. Other voices reject
# a speed they do not support, and the failure is invisible until a call
# arrives: the assistant cannot synthesize its greeting and hangs up after
# one second with Reason=greeting_error. Telnyx Ultra answers 400 (code
# 90103) on the text-to-speech endpoint at 0.5 and at 1.8 or more, so the
# guarded range stays inside the values a supported voice can honor and
# administrators still verify their own voice (ADR-057).
MIN_VOICE_SPEED = 0.5
MAX_VOICE_SPEED = 1.5

# Telnyx keeps prompting the model with a silence event and never ends the
# conversation on its own: an abandoned call was observed answering 45 such
# events over 17 minutes. A caller-silence timeout is the only hard stop, so
# assistants get one by default. Telnyx accepts 10 to 14,400 seconds.
DEFAULT_USER_IDLE_TIMEOUT_SECS = 60
MIN_USER_IDLE_TIMEOUT_SECS = 10
MAX_USER_IDLE_TIMEOUT_SECS = 14400

# Turn taking for a non turn-taking transcription model such as
# deepgram/nova-3 is decided by interruption_settings, not by the
# transcription settings. Telnyx accounts were observed with a
# 0.1 second endpointing plan, which treats a pause inside one thought as
# the end of the turn: on a live call the assistant started answering
# 0.4 seconds into the caller's next words. These defaults wait long
# enough for a mid-sentence pause and stay well below a felt delay.
DEFAULT_START_SPEAKING_WAIT_SECS = 0.4
DEFAULT_ENDPOINTING_PUNCTUATION_SECS = 0.3
DEFAULT_ENDPOINTING_NO_PUNCTUATION_SECS = 1.0
DEFAULT_ENDPOINTING_NUMBER_SECS = 0.6
MAX_TURN_TAKING_SECS = 10.0

# Telnyx merges updates, so an omitted value keeps the previous one. These
# settings cannot be reset: null is rejected or breaks later updates.
PUBLISHED_REQUIRED = ("model", "voice", "transcription_model")

DEFAULT_INSTRUCTIONS = (
    "You are a professional voice receptionist. Be concise, transparent, "
    "and use the available Odoo tools only when they are needed."
)
DEFAULT_GREETING = (
    "Hello! I can register your request or connect you with a colleague. "
    "Before I do, could you briefly tell me what you are calling about?"
)
CONTACT_GREETING = (
    "Hello, %(customer_name)s. Am I speaking with %(customer_name)s? "
    "I can register your request or connect you with a colleague. Before I "
    "do, could you briefly tell me what you are calling about?"
)
DEFAULT_WARM_TRANSFER_INSTRUCTIONS = (
    "Greet the recipient and briefly explain the caller's confirmed identity, "
    "the reason for the call, the relevant context, and the agreed next step. "
    "Ask whether the recipient is ready, then bridge the caller. Never present "
    "an unconfirmed identity as fact."
)

REMOTE_FIELDS = {
    "name", "description", "instructions", "greeting", "model",
    "voice", "voice_speed", "language_boost", "expressive_mode",
    "transcription_model",
    "transcription_language", "time_limit_secs", "user_idle_timeout_secs",
    "allow_interruptions", "protect_greeting", "start_speaking_wait_secs",
    "endpointing_punctuation_secs", "endpointing_no_punctuation_secs",
    "endpointing_number_secs",
    "record_calls",
    "language_mode", "default_lang",
    "memory_enabled", "enable_contact_tools", "enable_crm_tools",
    "structured_intake", "callback_employee", "enable_helpdesk_tools", "active", "receptionist_mode",
    "transfer_enabled", "manager", "transfer_callflows",
    "check_registration_before_transfer", "warm_transfer_instructions",
    "warm_transfer_message_delay_ms", "require_transfer_acceptance",
    "transfer_acceptance_timeout", "keypad_acceptance",
}


class TelnyxAIAssistant(models.Model):
    _name = "connect.telnyx.ai_assistant"
    _description = "Telnyx AI Assistant"
    _order = "name"

    sid = fields.Char(string="Telnyx ID", readonly=True, copy=False, index=True, groups=ASSISTANT_CONFIG)
    version_id = fields.Char(readonly=True, copy=False, groups=ASSISTANT_CONFIG)
    name = fields.Char(required=True)
    description = fields.Text(groups=ASSISTANT_CONFIG)
    instructions = fields.Text(
        groups=ASSISTANT_CONFIG,
        required=True,
        default=DEFAULT_INSTRUCTIONS,
    )
    greeting = fields.Text(default=DEFAULT_GREETING, groups=ASSISTANT_CONFIG)
    model = fields.Char(
        groups=ASSISTANT_CONFIG,
        help="Leave empty before the first publication to start with the "
             "Telnyx default model. A published assistant can change its "
             "model but not clear it.")
    voice_language = fields.Selection(
        groups=ASSISTANT_CONFIG,
        selection="_get_voice_language_selection",
        compute="_compute_voice_language", store=True, readonly=False,
        string="Voice Language",
        help="Language filter for the voice catalog. It narrows the voice "
             "list only and is never published to Telnyx.")
    voice_provider = fields.Selection(
        groups=ASSISTANT_CONFIG,
        selection="_get_voice_provider_selection",
        compute="_compute_voice_provider", store=True, readonly=False,
        string="Voice Provider",
        help="Provider filter for the voice catalog. It narrows the voice "
             "list only and is never published to Telnyx.")
    voice = fields.Char(
        groups=ASSISTANT_CONFIG,
        default=DEFAULT_VOICE,
        help="Telnyx voice used by the assistant, selected from the voices "
             "available to the account. Choose a multilingual voice such as "
             "Telnyx Ultra, Azure Multilingual, MiniMax, or Inworld when one "
             "assistant must speak several languages. A published assistant "
             "can change its voice but not clear it.")
    voice_label = fields.Char(
        groups=ASSISTANT_CONFIG,
        compute="_compute_voice_label", string="Voice Name",
        help="Catalog name of the selected voice.")
    voice_is_expressive = fields.Boolean(
        groups=ASSISTANT_CONFIG,
        compute="_compute_voice_is_expressive",
        string="Voice Supports Expression",
        help="Technical flag driving the visibility of Expressive Mode.")
    voice_speed = fields.Float(
        groups=ASSISTANT_CONFIG,
        default=1.0,
        help="Speech rate multiplier between 0.5 and 1.5. Telnyx rejects a "
             "speed the selected voice does not support, and such a call "
             "ends after one second without a greeting. Telnyx Ultra needs "
             "at least 0.8; keep 1.0 when unsure.")
    language_boost = fields.Selection(
        LANGUAGE_BOOST_SELECTION,
        groups=ASSISTANT_CONFIG,
        string="Voice Language Boost",
        help="Optional Telnyx TTS language hint. Use Automatic for supported "
             "multilingual voices, an explicit provider-supported language, "
             "or leave empty to keep the provider default.",
    )
    expressive_mode = fields.Boolean(
        groups=ASSISTANT_CONFIG,
        string="Expressive Mode",
        help="Allow supported voices such as Telnyx Ultra to add contextual "
             "expression. Leave disabled for voices that do not support it.",
    )
    transcription_model = fields.Char(
        groups=ASSISTANT_CONFIG,
        default="deepgram/nova-3",
        help="Speech recognition model. Telnyx recommends deepgram/nova-3 "
             "for multilingual assistants. A published assistant can change "
             "this model but not clear it."
    )
    transcription_language = fields.Char(
        groups=ASSISTANT_CONFIG,
        default="auto",
        help="Speech recognition language. Use auto for multilingual "
             "detection, or a supported language code to constrain it."
    )
    language_mode = fields.Selection(
        [
            ("contact", "Contact Language, Then Auto-Detect"),
            ("fixed", "Fixed Agent Language"),
            ("automatic", "Automatic Detection"),
        ],
        groups=ASSISTANT_CONFIG,
        default="contact", required=True,
        help="Contact mode uses the language of the single contact matched "
             "by phone, then follows an explicit caller language change. "
             "Fixed mode always uses the agent language. Automatic mode "
             "starts with the agent language and detects the caller's "
             "language from speech.",
    )
    default_lang = fields.Many2one(
        "res.lang", string="Agent Language", ondelete="restrict",
        groups=ASSISTANT_CONFIG,
        default=lambda self: self.env["res.lang"].search([
            ("code", "=", self.env.user.lang or "en_US")
        ], limit=1),
        help="Greeting and fallback conversation language when no unique "
             "contact language is available. Activate additional Odoo "
             "languages before assigning them to contacts."
    )
    time_limit_secs = fields.Integer(default=1800, required=True, groups=ASSISTANT_CONFIG)
    user_idle_timeout_secs = fields.Integer(
        groups=ASSISTANT_CONFIG,
        string="Caller Silence Timeout (s)",
        default=DEFAULT_USER_IDLE_TIMEOUT_SECS,
        help="Stop the assistant after this much caller silence. Telnyx "
             "accepts 10 to 14,400 seconds. Set to 0 to let the assistant "
             "keep answering silence for the whole call time limit, which "
             "leaves an abandoned call running until the time limit expires.")
    allow_interruptions = fields.Boolean(
        groups=ASSISTANT_CONFIG,
        string="Caller Can Interrupt",
        default=True,
        help="Let the caller cut the assistant off mid-sentence. Disable "
             "only for scripted announcements.")
    protect_greeting = fields.Boolean(
        groups=ASSISTANT_CONFIG,
        string="Protect Greeting",
        default=False,
        help="Ignore the caller until the greeting has finished playing.")
    start_speaking_wait_secs = fields.Float(
        groups=ASSISTANT_CONFIG,
        string="Wait Before Speaking (s)",
        default=DEFAULT_START_SPEAKING_WAIT_SECS,
        help="Silence the assistant waits through before it starts its "
             "answer. Lower values make it jump into the caller's pauses.")
    endpointing_punctuation_secs = fields.Float(
        groups=ASSISTANT_CONFIG,
        string="Pause After Punctuation (s)",
        default=DEFAULT_ENDPOINTING_PUNCTUATION_SECS,
        help="Silence that ends the caller's turn when the transcript "
             "already looks like a finished sentence.")
    endpointing_no_punctuation_secs = fields.Float(
        groups=ASSISTANT_CONFIG,
        string="Pause Without Punctuation (s)",
        default=DEFAULT_ENDPOINTING_NO_PUNCTUATION_SECS,
        help="Silence that ends the caller's turn when the transcript has "
             "no sentence end yet. This is the value that stops the "
             "assistant from answering a pause taken in the middle of a "
             "thought, so keep it the longest of the three.")
    endpointing_number_secs = fields.Float(
        groups=ASSISTANT_CONFIG,
        string="Pause After Numbers (s)",
        default=DEFAULT_ENDPOINTING_NUMBER_SECS,
        help="Silence that ends the caller's turn while they are dictating "
             "digits, such as a phone number or an order reference.")
    record_calls = fields.Boolean(default=False, groups=ASSISTANT_CONFIG)
    memory_enabled = fields.Boolean(
        groups=ASSISTANT_CONFIG,
        default=False,
        help="Let Telnyx retrieve recent conversations for the same caller. "
             "Telnyx stores this history independently of Connect Hindsight.",
    )
    enable_contact_tools = fields.Boolean(
        groups=ASSISTANT_CONFIG,
        default=True,
        help="Allow the assistant to find one unambiguous Odoo contact and "
             "add internal notes to it.",
    )
    callback_employee = fields.Many2one(
        "connect.user", string="Callback operator", ondelete="set null", copy=False,
        groups="connect.group_admin",
        help="Assign a phone activity when the caller explicitly requests a callback. "
             "For missed calls the original recipient takes priority. Leave empty to disable.",
    )
    enable_crm_tools = fields.Boolean(
        groups=ASSISTANT_CONFIG,
        default=False,
        help="Allow the assistant to create or update an Odoo CRM lead.",
    )
    enable_helpdesk_tools = fields.Boolean(
        groups=ASSISTANT_CONFIG,
        default=False,
        help="Allow the assistant to create or update an Odoo Helpdesk ticket.",
    )
    receptionist_mode = fields.Selection(
        [("personal", "Personal Receptionist"),
         ("company", "Company Receptionist"),
         ("employee", "Employee Assistant")],
        groups=ASSISTANT_CONFIG,
        required=True, default="personal",
    )
    transfer_enabled = fields.Boolean(default=True, groups=ASSISTANT_CONFIG)
    manager = fields.Many2one(
        "connect.user", ondelete="set null",
        groups=ASSISTANT_CONFIG,
        help="The transfer destination when someone calls the receptionist directly.",
    )
    share_for_unanswered_calls = fields.Boolean(
        groups=ASSISTANT_CONFIG,
        string="Allow All Users to Choose This Assistant", default=False, copy=False,
        help="Any Connect user can select this assistant in Call Settings. "
             "It answers missed calls on behalf of the person the caller tried to reach. "
             "Turning this on leaves everyone's current call settings unchanged.",
    )
    transfer_callflows = fields.Many2many(
        "connect.telnyx.callflow",
        "connect_telnyx_ai_assistant_callflow_rel",
        "assistant_id", "callflow_id",
        groups=ASSISTANT_CONFIG,
        string="Department Call Flows",
        help="Company departments the assistant may transfer to. Their ring "
             "users become the available human recipients.",
    )
    check_registration_before_transfer = fields.Boolean(
        groups=ASSISTANT_CONFIG,
        default=True,
        help="Use Telnyx live SIP registration status to omit definitely "
             "offline SIP and WebRTC devices. API errors remain advisory.",
    )
    warm_transfer_instructions = fields.Text(
        groups=ASSISTANT_CONFIG,
        required=True, default=DEFAULT_WARM_TRANSFER_INSTRUCTIONS,
    )
    require_transfer_acceptance = fields.Boolean(
        groups=ASSISTANT_CONFIG,
        string="Require the recipient to accept",
        help="Only connect the caller after a private, explicit acceptance. "
             "Test that the caller can hear the assistant again after a "
             "refusal or timeout before using this route.",
    )
    transfer_acceptance_timeout = fields.Integer(
        groups=ASSISTANT_CONFIG,
        string="Time to accept (seconds)", default=60, required=True,
    )
    warm_transfer_message_delay_ms = fields.Integer(
        groups=ASSISTANT_CONFIG,
        string="Warm Transfer Message Delay (ms)",
        default=2000,
        help="Wait after the recipient answers before playing the private "
             "briefing. Set to 0 to restore immediate playback if the delay "
             "does not improve WebRTC audio.",
    )
    domain = fields.Many2one(
        "connect.telnyx.domain", ondelete="set null",
        groups=ASSISTANT_CONFIG,
        default=lambda self: self.env["connect.telnyx.domain"].search(
            [], limit=1),
        help="SIP domain used to call this assistant by extension.",
    )
    exten = fields.Many2one(
        "connect.telnyx.exten", ondelete="set null", readonly=True,
        string="Telnyx Extension", copy=False,
    )
    exten_number = fields.Char(
        related="exten.number", store=True, string="Extension Number",
    )
    sip_uri = fields.Char(compute="_compute_sip_uri", string="SIP URI", groups=ASSISTANT_CONFIG)
    transfer_tool_sid = fields.Char(
        groups=ASSISTANT_CONFIG,
        string="Telnyx Transfer Tool ID", readonly=True, copy=False,
        help="Odoo keeps this library ID when transfers are disabled. The next "
             "push detaches the tool and a later push can reuse it.",
    )
    active = fields.Boolean(default=True)
    imported = fields.Boolean(readonly=True, copy=False, groups=ASSISTANT_CONFIG)
    last_sync_at = fields.Datetime(readonly=True, copy=False, groups=ASSISTANT_CONFIG)
    tool_token = fields.Char(
        readonly=True, copy=False,
        groups="connect.group_admin,base.group_erp_manager",
    )

    if release.version_info[0] >= 19:
        _sid_unique = Constraint(
            "UNIQUE(sid)", "A Telnyx AI Assistant ID must be unique."
        )
    else:
        _sql_constraints = [
            (
                "sid_unique",
                "UNIQUE(sid)",
                "A Telnyx AI Assistant ID must be unique.",
            )
        ]

    @api.constrains("share_for_unanswered_calls", "manager", "receptionist_mode")
    def _check_shared_assignments(self):
        for rec in self:
            if rec.share_for_unanswered_calls and rec.receptionist_mode == "personal":
                continue
            domain = [
                ("telnyx_fallback_assistant", "=", rec.id),
                "|", "|", "|",
                ("telnyx_unavailable_action", "=", "ai_assistant"),
                ("telnyx_busy_action", "=", "ai_assistant"),
                ("telnyx_no_answer_action", "=", "ai_assistant"),
                ("telnyx_unreachable_action", "=", "ai_assistant"),
            ]
            if rec.receptionist_mode == "personal":
                domain.append(("id", "!=", rec.manager.id))
            if self.env["connect.user"].sudo().search(domain, limit=1):
                raise ValidationError(translate(
                    "Change the affected users' call settings first. "
                    "They still use this assistant for missed calls."
                ))

    @api.constrains("time_limit_secs")
    def _check_time_limit(self):
        for rec in self:
            if rec.time_limit_secs < 30 or rec.time_limit_secs > 14400:
                raise ValidationError(
                    "The AI assistant call limit must be between 30 and "
                    "14,400 seconds."
                )

    @api.constrains("voice_speed")
    def _check_voice_speed(self):
        for rec in self:
            if not (MIN_VOICE_SPEED <= rec.voice_speed <= MAX_VOICE_SPEED):
                raise ValidationError(
                    "The AI assistant voice speed must be between {} and "
                    "{}. Telnyx rejects a speed the selected voice does not "
                    "support and the assistant then hangs up without a "
                    "greeting.".format(MIN_VOICE_SPEED, MAX_VOICE_SPEED)
                )

    @api.constrains("user_idle_timeout_secs")
    def _check_user_idle_timeout(self):
        for rec in self:
            value = rec.user_idle_timeout_secs
            if value and not (
                MIN_USER_IDLE_TIMEOUT_SECS <= value
                <= MAX_USER_IDLE_TIMEOUT_SECS
            ):
                raise ValidationError(
                    "The caller silence timeout must be 0 or between {} and "
                    "{} seconds.".format(
                        MIN_USER_IDLE_TIMEOUT_SECS,
                        MAX_USER_IDLE_TIMEOUT_SECS)
                )

    @api.constrains(
        "start_speaking_wait_secs", "endpointing_punctuation_secs",
        "endpointing_no_punctuation_secs", "endpointing_number_secs")
    def _check_turn_taking_delays(self):
        fields_to_check = (
            "start_speaking_wait_secs", "endpointing_punctuation_secs",
            "endpointing_no_punctuation_secs", "endpointing_number_secs",
        )
        for rec in self:
            for name in fields_to_check:
                if not (0 <= rec[name] <= MAX_TURN_TAKING_SECS):
                    raise ValidationError(
                        "'{}' must be between 0 and {} seconds.".format(
                            rec._fields[name].string, MAX_TURN_TAKING_SECS)
                    )

    @api.constrains("transfer_acceptance_timeout")
    def _check_transfer_acceptance_timeout(self):
        for rec in self:
            if not 10 <= rec.transfer_acceptance_timeout <= 600:
                raise ValidationError("Allow 10 to 600 seconds for transfer acceptance.")

    @api.constrains("warm_transfer_message_delay_ms")
    def _check_warm_transfer_message_delay(self):
        for rec in self:
            if rec.warm_transfer_message_delay_ms < 0:
                raise ValidationError(
                    "The warm transfer message delay cannot be negative."
                )

    @api.model
    def _voice_catalog(self):
        """Account voice catalog usable by an AI assistant.

        The cache belongs to the admin-only settings model while assistants
        are readable by every Connect user, so the catalog is read with
        sudo(); nothing but voice names reaches the caller.
        """
        return self.env["connect.settings"].sudo()._get_cached_telnyx_voices(
            include_basic=False)

    @api.model
    def _get_voice_language_selection(self):
        settings = self.env["connect.settings"].sudo()
        languages = {
            voice["language"] for voice in self._voice_catalog()
            if voice["language"]
        }
        # Keep the default reachable when the catalog was never fetched.
        languages.add(DEFAULT_VOICE_LANGUAGE)
        return sorted(
            ((language, settings._get_telnyx_language_label(language))
             for language in languages),
            key=lambda item: item[1],
        )

    @api.model
    def _get_voice_provider_selection(self):
        settings = self.env["connect.settings"].sudo()
        providers = {
            voice["provider"] for voice in self._voice_catalog()
            if voice["provider"]
        }
        providers.add(DEFAULT_VOICE_PROVIDER)
        return sorted(
            ((provider, settings._get_telnyx_provider_label(provider))
             for provider in providers),
            key=lambda item: item[1],
        )

    @api.depends("voice")
    def _compute_voice_language(self):
        """Follow the selected voice, but never wipe a manual filter.

        Telnyx reports no language for some account-scoped voices, and the
        filters are also what the selector searches with, so an unknown or
        cleared voice keeps whatever the administrator picked. The two
        filters compute separately: Odoo skips the whole compute of a group
        of fields as soon as one of them is written explicitly.
        """
        catalog = {voice["id"]: voice for voice in self._voice_catalog()}
        # A refreshed catalog can drop a language, and assigning a value the
        # Selection no longer offers raises on the Odoo series that validate
        # a dynamic selection on write.
        allowed = {key for key, _label in self._get_voice_language_selection()}
        for rec in self:
            entry = catalog.get(rec.voice) or {}
            language = (
                entry.get("language") or rec.voice_language
                or DEFAULT_VOICE_LANGUAGE)
            rec.voice_language = (
                language if language in allowed else DEFAULT_VOICE_LANGUAGE)

    @api.depends("voice")
    def _compute_voice_provider(self):
        catalog = {voice["id"]: voice for voice in self._voice_catalog()}
        allowed = {key for key, _label in self._get_voice_provider_selection()}
        for rec in self:
            entry = catalog.get(rec.voice) or {}
            provider = (
                entry.get("provider") or rec.voice_provider
                or self._voice_provider_from_id(rec.voice)
                or DEFAULT_VOICE_PROVIDER)
            rec.voice_provider = (
                provider if provider in allowed else DEFAULT_VOICE_PROVIDER)

    @api.model
    def _voice_provider_from_id(self, voice_id):
        prefix = (voice_id or "").split(".")[0].lower()
        return prefix if prefix in TELNYX_PROVIDER_LABELS else ""

    @api.depends("voice")
    def _compute_voice_label(self):
        catalog = {voice["id"]: voice for voice in self._voice_catalog()}
        for rec in self:
            entry = catalog.get(rec.voice) or {}
            rec.voice_label = entry.get("name") or rec.voice or ""

    @api.depends("voice")
    def _compute_voice_is_expressive(self):
        for rec in self:
            rec.voice_is_expressive = (rec.voice or "").startswith(
                EXPRESSIVE_VOICE_PREFIX)

    @api.onchange("voice_language", "voice_provider")
    def _onchange_voice_filters(self):
        if not self.voice:
            return
        # A new form also runs this onchange. Keep a voice the cached catalog
        # does not list yet, unless its ID names a different provider.
        entry = next((
            item for item in self._voice_catalog()
            if item["id"] == self.voice
        ), {})
        language = entry.get("language")
        provider = entry.get("provider") or self._voice_provider_from_id(self.voice)
        if (language and language != self.voice_language
                or provider and provider != self.voice_provider):
            self.voice = False

    @api.onchange("voice")
    def _onchange_voice_expression(self):
        if self.expressive_mode and not (self.voice or "").startswith(
                EXPRESSIVE_VOICE_PREFIX):
            self.expressive_mode = False

    @api.model
    def telnyx_get_voice_options(self, language, provider, search="",
                                 limit=80):
        """Autocomplete source of the assistant voice selector."""
        return self.env["connect.settings"].sudo().telnyx_get_voice_options(
            language, provider, search=search, limit=limit,
            include_basic=False)

    @api.model
    def telnyx_get_voice_label(self, voice_id):
        """Readable name of one voice id, for the selector and the list."""
        return self.env["connect.settings"].sudo().telnyx_get_voice_label(
            voice_id)

    @api.model
    def telnyx_preview_voice(self, voice, voice_speed=1.0, text=None):
        """Synthesize a sample of the selected voice through Telnyx.

        Every Connect user may read an assistant, but this call spends
        Telnyx text-to-speech credit, so only administrators can trigger it.
        """
        if not self.env.su and not self.env.user.has_group(
                "connect.group_admin"):
            raise AccessError(
                "Only Connect administrators can preview a voice.")
        sample = (text or "").strip()
        # A greeting carrying dynamic variables would be read out with its
        # placeholder syntax, so such a text is replaced by the default one.
        if not sample or VOICE_SAMPLE_PLACEHOLDER_RE.search(sample):
            sample = None
        return self.env["connect.settings"].sudo()._telnyx_voice_sample(
            voice, sample, voice_speed)

    @api.depends("exten.number", "domain.domain_name")
    def _compute_sip_uri(self):
        for rec in self:
            if rec.exten and rec.domain and rec.domain.domain_name:
                rec.sip_uri = "sip:{}@{}".format(
                    rec.exten.number, rec.domain.domain_name)
            else:
                rec.sip_uri = ""

    @api.model
    def _unwrap(self, response):
        data = response.get("data", response) if isinstance(response, dict) else response
        if isinstance(response, dict) and has_errors(response):
            raise ValidationError("Telnyx reported an error. Check the result in Telnyx.")
        return data

    @api.model
    def _created_resource_id(self, data):
        sid = data.get("id") if isinstance(data, dict) else None
        if not isinstance(sid, str) or not IDENTIFIER.fullmatch(sid):
            raise ValidationError("Telnyx did not return a valid resource ID.")
        return sid

    def _variables_url(self):
        self.ensure_one()
        api_url = self.env["connect.settings"].sudo().get_param("api_url")
        return callback_url(
            api_url, "telnyx/webhook/assistant/{}/variables".format(self.id)
        )

    def _tool_url(self, tool_name):
        self.ensure_one()
        api_url = self.env["connect.settings"].sudo().get_param("api_url")
        return callback_url(
            api_url,
            "telnyx/webhook/assistant/{}/tool/{}".format(self.id, tool_name),
        )

    def _webhook_tool(self, name, description, properties, required=None):
        self.ensure_one()
        return {
            "type": "webhook",
            "webhook": {
                "name": name,
                "description": description,
                "url": self._tool_url(name),
                "method": "POST",
                "headers": [
                    {
                        "name": "X-Odoo-Telnyx-Token",
                        "value": self.sudo().tool_token,
                    }
                ],
                "body_parameters": {
                    "type": "object",
                    "properties": properties,
                    "required": required or [],
                    "additionalProperties": False,
                },
                "timeout_ms": 5000,
            },
        }

    def _tool_payload(self):
        self.ensure_one()
        # An assistant imported from Telnyx already carries its own
        # hangup tool; sending ours would add a second one and Telnyx
        # rejects the update ("Only one tool of type 'hangup'").
        tools = [] if (self.imported and self.sid) else [
            {"type": "hangup", "hangup": {}}]
        tools.append(self._webhook_tool(
            "register_call_request",
            "Register the caller's qualified request on the current Odoo call.",
            {
                "title": {
                    "type": "string",
                    "description": "Short request title.",
                },
                "summary": {
                    "type": "string",
                    "description": (
                        "Factual summary of the reason, context, and outcome."
                    ),
                },
                **({
                    "callback_requested": {
                        "type": "boolean",
                        "description": "True only after the caller agrees to a human callback on this number.",
                    },
                    "callback_at": {
                        "type": "string",
                        "description": "Optional agreed future local time in ISO 8601 with UTC offset. "
                                       "Omit if no exact time was agreed.",
                    },
                } if self.sudo().callback_employee else {}),
                "requested_action": {
                    "type": "string",
                    "description": "Agreed next step or requested follow-up.",
                },
            },
            ["title", "summary"],
        ))
        if self.enable_contact_tools:
            tools.extend([
                self._webhook_tool(
                    "lookup_contact",
                    "Find the Odoo contact for the person on this call.",
                    {},
                ),
                self._webhook_tool(
                    "add_contact_note",
                    "Add an internal note to the current Odoo contact.",
                    {
                        "note": {
                            "type": "string",
                            "description": "Short factual note from the call.",
                        },
                    },
                    ["note"],
                ),
            ])
        if self._crm_tool_available():
            tools.append(self._webhook_tool(
                "upsert_crm_lead",
                "Create or update the open CRM lead for this caller.",
                {
                    "title": {"type": "string"},
                    "note": {"type": "string"},
                },
                ["title", "note"],
            ))
        if self._helpdesk_tool_available():
            tools.append(self._webhook_tool(
                "upsert_helpdesk_ticket",
                "Create or update the open Helpdesk ticket for this caller.",
                {
                    "title": {"type": "string"},
                    "note": {"type": "string"},
                },
                ["title", "note"],
            ))
        return tools

    def _crm_tool_available(self):
        return (self.enable_crm_tools and "crm.lead" in self.env
                and hasattr(self.env["crm.lead"], "get_lead_by_number"))

    def _helpdesk_tool_available(self):
        return (self.enable_helpdesk_tools and "helpdesk.ticket" in self.env
                and hasattr(self.env["helpdesk.ticket"], "get_ticket_by_number"))

    def _effective_instructions(self):
        self.ensure_one()
        mode_text = (
            "You represent the configured manager."
            if self.receptionist_mode == "personal"
            else "You replace the company IVR and choose the appropriate "
                 "configured department."
        )
        policy = (
            "Odoo receptionist policy:\n"
            "- {}\n"
            "- Explain that you can register a request or connect the caller.\n"
            "- Begin in {{{{conversation_language_name}}}} "
            "({{{{conversation_language}}}}). The selected language source is "
            "{{{{conversation_language_source}}}}.\n"
            "- If {{{{language_switch_allowed}}}} is true and the caller clearly "
            "uses another language, switch to it and continue in that "
            "language. Otherwise keep using the selected language.\n"
            "- Before any transfer, determine why the caller is calling, the "
            "relevant context, and the requested outcome.\n"
            "- If customer_name is present, ask whether you are speaking with "
            "that person. Do not treat the identity as confirmed until the "
            "caller explicitly confirms it.\n"
            "- Never guess an identity when the contact match is ambiguous.\n"
            "- If {{{{personal_assistant_fallback}}}} is true, ask focused "
            "follow-up questions to clarify the request, urgency when relevant, "
            "and the requested next step for the person you represent. "
            "Take a message without trying to transfer the call.\n"
            "{}"
            "- Use register_call_request after the caller agrees that the "
            "qualified request should be saved.\n"
            "- If a transfer does not connect, for any reason, say so to the "
            "caller, never wait in silence, and continue the conversation by "
            "offering to register the request instead. {}\n"
            "\n"
            "How to speak:\n"
            "- Answer in at most two short sentences. Say the one thing that "
            "moves the call forward and stop.\n"
            "- Ask one question at a time and ask it directly, without "
            "explaining why you need the answer.\n"
            "- Do not repeat back what the caller just said and do not "
            "summarize your own previous sentence. Confirm an understanding "
            "only once, in a few words.\n"
            "- Never narrate the call or the connection. No 'I hear you', no "
            "'the connection is back', no 'briefly', no 'regarding your "
            "question', no announcing what you are about to do.\n"
            "- Never repeat a sentence you already said in this call. If the "
            "caller did not react, say something shorter instead.\n"
            "- If the caller does not answer after two attempts, say goodbye "
            "once and end the call with the hangup tool instead of waiting or "
            "repeating yourself."
        ).format(mode_text, self._transfer_instructions(),
                 "Never retry a transfer." if self.keypad_acceptance else
                 "Retry a transfer only if the caller asks for one.")
        if self.transfer_enabled and self.require_transfer_acceptance:
            policy += (
                "\n- Never bridge before the recipient explicitly accepts. "
                "On refusal, timeout or failed consultation, return to the caller. "
                "Keep the consultation private and offer to take a message or "
                "request a callback. Wait for the caller's consent."
            )
        if self.sudo().callback_employee:
            policy += (
                "\n- For a human callback, confirm the caller wants a call on this same number. "
                "Then use register_call_request with callback_requested true. The current UTC time is "
                "{{odoo_now_utc}}. Ask about the timezone before including an exact callback_at. "
                "If no time is agreed, omit callback_at. Never invent a date or time. "
                "Only say the request was assigned if the tool returns callback_assigned true. "
                "Do not guarantee a specific response time."
            )
        return "{}\n\n{}".format((self.instructions or "").strip(), policy)

    def _transfer_instructions(self):
        if self.keypad_acceptance and self.transfer_enabled:
            return self._keypad_instructions()
        return (
            "- Use the Transfer tool only for a target it currently offers. "
            "If no target is available, offer to register the request instead.\n"
            "- During a warm transfer, brief the recipient before bridging the caller.\n"
        )

    def _has_transfer_configuration(self):
        self.ensure_one()
        if not self.transfer_enabled:
            return False
        if self.receptionist_mode == "personal":
            return bool(self.manager)
        return bool(self.transfer_callflows)

    def _transfer_acceptance(self):
        self.ensure_one()
        return {
            "enabled": self.require_transfer_acceptance,
            "require_acceptance": self.require_transfer_acceptance,
            "end_user_target_context_mode": "private",
            "timeout_secs": self.transfer_acceptance_timeout,
        }

    def _require_ai_admin(self):
        if not (self.env.su or self.env.user.has_group("connect.group_admin")):
            raise AccessError("Only Connect administrators can manage AI assistants.")
        check_access(self, "write")

    @staticmethod
    def _acceptance_collision(tool):
        # Telnyx disables native acceptance on a name collision, including shared tools.
        if not isinstance(tool, dict) or not isinstance(tool.get("type"), str):
            return True
        definition = tool.get(tool["type"])
        names = [tool.get("name"), tool.get("type")]
        if isinstance(definition, dict):
            names.append(definition.get("name"))
        return any(isinstance(name, str) and name.strip().lower() == "complete_transfer" for name in names)

    def _transfer_check_problem(self):
        """Return a local explanation. Do not copy any provider message or tool data."""
        self.ensure_one()
        if not self.require_transfer_acceptance or not self._has_transfer_configuration():
            return "Enable recipient acceptance and choose a manager or department first."
        if not (IDENTIFIER.fullmatch(self.sid or "") and self.version_id
                and (self.keypad_acceptance or self.transfer_tool_sid)):
            return "Publish this assistant and its transfer settings before checking the deployed version."
        path = "ai/assistants/{}".format(self.sid)
        api_request = self.env["connect.settings"]._telnyx_api_request
        try:
            remote = self._unwrap(api_request(
                "GET", path, params={"fetch_dynamic_variables_from_webhook": "false"}, timeout=1))
            if (not isinstance(remote, dict) or remote.get("id") != self.sid
                    or remote.get("version_id") != self.version_id
                    or not isinstance(remote.get("tools"), list)):
                return "Check the live assistant version and publish the reviewed configuration again."
            if self.keypad_acceptance:
                problem = self._keypad_configuration_problem(remote)
                if problem:
                    return problem
                if api_request("GET", path + "/canary-deploys", timeout=1, allow_missing=True) is not None:
                    return "Finish the traffic split before enabling strict transfers."
                return False
            if any(self._acceptance_collision(tool) for tool in remote["tools"]):
                return "Review the tool list. Telnyx reserves complete_transfer for recipient acceptance."
            transfers = [t for t in remote["tools"]
                         if isinstance(t, dict) and t.get("type") == "transfer"]
            if len(transfers) != 1 or transfers[0].get("shared") is not True:
                return "Attach exactly one shared Transfer tool to the live assistant."
            transfer = transfers[0].get("transfer")
            expected = self._transfer_tool_payload()["transfer"]
            if (not isinstance(transfer, dict)
                    or any(transfer.get(name) != expected[name] for name in
                           ("targets", "from", "warm_transfer_instructions"))
                    or (transfer.get("warm_message_delay_ms") or 0) != (expected["warm_message_delay_ms"] or 0)):
                return "Publish the current dynamic destinations, caller ID, briefing and delay from Odoo."
            detection = transfer.get("voicemail_detection")
            action = detection.get("on_voicemail_detected") if isinstance(detection, dict) else None
            if (not isinstance(action, dict) or action.get("action") != "stop_transfer"
                    or detection.get("detection_mode") != "premium"):
                return "Restore premium voicemail detection with stop-transfer handling."
            option = transfer.get("warm_transfer_acceptance")
            if (not isinstance(option, dict) or option.get("enabled") is not True
                    or option.get("require_acceptance") is not True
                    or option.get("end_user_target_context_mode", "private") != "private"
                    or option.get("timeout_secs", 60) != self.transfer_acceptance_timeout):
                return "Check mandatory acceptance, private context and the configured timeout in the live tool."
            # A traffic split may select another revision with different tools.
            if api_request("GET", path + "/canary-deploys", timeout=1, allow_missing=True) is not None:
                return "Finish the traffic split before enabling strict transfers."
        except (UserError, ValueError, TypeError):
            return "Telnyx did not confirm the active settings. Check the connection and try again."
        return False

    def _strict_transfer_ready(self):
        return not self._transfer_check_problem()

    def action_check_transfer_acceptance(self):
        self.ensure_one()
        self._require_ai_admin()
        self.env["connect.settings"]._telnyx_check_binding()
        problem = self._transfer_check_problem()
        return {
            "type": "ir.actions.client", "tag": "display_notification", "params": {
                "type": "warning" if problem else "success", "sticky": True,
                "title": "Transfer destinations withheld" if problem else "Published acceptance settings match",
                "message": problem or (
                    "No call was made. Test two-way audio after acceptance. On separate calls, "
                    "verify that the caller hears the assistant again after refusal and after timeout."),
            },
        }

    def _transfer_tool_payload(self):
        self.ensure_one()
        briefing = (self.warm_transfer_instructions or "").strip() or DEFAULT_WARM_TRANSFER_INSTRUCTIONS
        if self.require_transfer_acceptance:
            briefing += (
                " Ask if the recipient accepts the call. Wait for an explicit yes "
                "before completing the transfer. Never treat silence as agreement."
            )
        return {
            "type": "transfer",
            "display_name": "Odoo warm transfer - {}".format(self.name),
            "transfer": {
                "targets": "{{transfer_targets}}",
                "from": "{{telnyx_agent_target}}",
                "warm_transfer_instructions": briefing,
                "warm_transfer_acceptance": self._transfer_acceptance(),
                "warm_message_delay_ms": (
                    self.warm_transfer_message_delay_ms or None
                ),
                "voicemail_detection": {
                    "detection_mode": "premium",
                    "on_voicemail_detected": {"action": "stop_transfer"},
                },
            },
            "timeout_ms": 5000,
        }

    def _sync_transfer_tool(self):
        self.ensure_one()
        if self.keypad_acceptance or not self._has_transfer_configuration():
            # The assistant update detaches the tool. A shared library entry
            # can still be referenced by a different or restorable assistant.
            return False
        settings = self.env["connect.settings"]
        payload = self._transfer_tool_payload()
        if self.transfer_tool_sid:
            try:
                self._unwrap(settings._telnyx_api_request(
                    "PATCH", "ai/tools/{}".format(self.transfer_tool_sid),
                    payload=payload,
                ))
            except ValidationError as exc:
                if "HTTP 404" not in str(exc):
                    raise
                self.with_context(
                    skip_telnyx_ai_sync=True).transfer_tool_sid = False
                return self._sync_transfer_tool()
            return self.transfer_tool_sid
        data = self._unwrap(settings._telnyx_api_request(
            "POST", "ai/tools", payload=payload)) or {}
        tool_sid = self._created_resource_id(data)
        self.with_context(skip_telnyx_ai_sync=True).transfer_tool_sid = tool_sid
        return tool_sid

    def _remote_payload(self):
        self.ensure_one()
        payload = {
            "name": self.name,
            "description": self.description or "",
            "instructions": self._effective_instructions(),
            "greeting": "{{odoo_initial_greeting}}",
            "dynamic_variables": self._partner_values(
                self.env["res.partner"], match_count=0
            ),
            "enabled_features": ["telephony"],
            "dynamic_variables_webhook_url": self._variables_url(),
            "dynamic_variables_webhook_timeout_ms": 5000,
            "tools": self._tool_payload(),
            "tool_ids": [self.transfer_tool_sid] if (
                not self.keypad_acceptance and self.transfer_tool_sid and self._has_transfer_configuration()) else [],
            "telephony_settings": {
                "time_limit_secs": self.time_limit_secs,
                # Telnyx treats null as "never stop", which is what let an
                # abandoned call answer silence events for 17 minutes.
                "user_idle_timeout_secs": (
                    self.user_idle_timeout_secs or None),
                "recording_settings": {
                    "enabled": self.record_calls,
                    "channels": "dual",
                    "format": "mp3",
                    "stop_on_conversation_end": True,
                },
            },
            "interruption_settings": {
                "enable": self.allow_interruptions,
                "disable_greeting_interruption": self.protect_greeting,
                "start_speaking_plan": {
                    "wait_seconds": self.start_speaking_wait_secs,
                    "transcription_endpointing_plan": {
                        "on_punctuation_seconds": (
                            self.endpointing_punctuation_secs),
                        "on_no_punctuation_seconds": (
                            self.endpointing_no_punctuation_secs),
                        "on_number_seconds": self.endpointing_number_secs,
                    },
                },
            },
            "privacy_settings": {"data_retention": True},
        }
        if self.model:
            payload["model"] = self.model
        if self.voice:
            voice_settings = {
                # Null restores the provider default. Omitting the key would
                # keep a hint that was cleared in Odoo.
                "language_boost": (
                    self._clean_language_boost(self.language_boost) or None),
                "voice": self.voice,
                "voice_speed": self.voice_speed,
                # The form hides the switch for a voice without expressive
                # support, so a value left over from an import or a voice
                # change must not keep travelling to Telnyx unseen.
                "expressive_mode": bool(
                    self.expressive_mode and self.voice_is_expressive),
            }
            payload["voice_settings"] = voice_settings
        transcription = {}
        if self.transcription_model:
            transcription["model"] = self.transcription_model
        if self.transcription_language:
            transcription["language"] = self.transcription_language
        elif self.sid:
            # Telnyx replaces null with the default language of the model.
            transcription["language"] = None
        if transcription:
            payload["transcription"] = transcription
        group_id = self.env["connect.settings"].sudo().get_param(
            "telnyx_ai_summary_group_id"
        )
        if self.sudo().structured_intake:
            group_id = self.env["connect.settings"].sudo().get_param("telnyx_intake_group_id")
            if not group_id:
                raise ValidationError("Synchronize the structured intake group before publishing.")
        if group_id:
            payload["insight_settings"] = {"insight_group_id": group_id}
        return payload

    @api.model
    def _clamp_voice_speed(self, speed):
        """Keep a remote speed inside the range Odoo accepts.

        A speed set outside Odoo would otherwise fail the local constraint
        and break the whole synchronization for one unusable value.
        """
        try:
            speed = float(speed)
        except (TypeError, ValueError):
            return 1.0
        return min(max(speed, MIN_VOICE_SPEED), MAX_VOICE_SPEED)

    @api.model
    def _clean_language_boost(self, value):
        """Drop a remote hint Odoo does not offer instead of failing sync."""
        allowed = {key for key, _label in LANGUAGE_BOOST_SELECTION}
        return value if value in allowed else False

    @api.model
    def _remote_values(self, data, imported=False):
        voice_settings = data.get("voice_settings") or {}
        transcription = data.get("transcription") or {}
        telephony = data.get("telephony_settings") or {}
        recording = telephony.get("recording_settings") or {}
        interruption = data.get("interruption_settings") or {}
        speaking = interruption.get("start_speaking_plan") or {}
        endpointing = speaking.get("transcription_endpointing_plan") or {}

        def pause(key, default):
            # Zero is a valid provider value. Only a missing one gets a default.
            value = endpointing.get(key)
            return default if value is None else value

        vals = {
            "sid": data.get("id"),
            "version_id": data.get("version_id"),
            "name": data.get("name") or "Telnyx AI Assistant",
            "description": data.get("description") or "",
            "instructions": data.get("instructions") or "Be helpful.",
            "greeting": data.get("greeting") or "",
            "model": data.get("model") or "",
            "voice": voice_settings.get("voice") or "",
            "voice_speed": self._clamp_voice_speed(
                voice_settings.get("voice_speed")
                or voice_settings.get("speed") or 1.0
            ),
            "language_boost": self._clean_language_boost(
                voice_settings.get("language_boost")),
            "expressive_mode": bool(
                voice_settings.get("expressive_mode")
                and (voice_settings.get("voice") or "").startswith(
                    EXPRESSIVE_VOICE_PREFIX)),
            "transcription_model": transcription.get("model") or "",
            "transcription_language": transcription.get("language") or "",
            "time_limit_secs": telephony.get("time_limit_secs") or 1800,
            "user_idle_timeout_secs": (
                telephony.get("user_idle_timeout_secs") or 0),
            "allow_interruptions": interruption.get("enable", True),
            "protect_greeting": bool(
                interruption.get("disable_greeting_interruption")),
            "start_speaking_wait_secs": (
                speaking.get("wait_seconds")
                if speaking.get("wait_seconds") is not None
                else DEFAULT_START_SPEAKING_WAIT_SECS),
            "endpointing_punctuation_secs": (
                pause("on_punctuation_seconds", DEFAULT_ENDPOINTING_PUNCTUATION_SECS)),
            "endpointing_no_punctuation_secs": (
                pause("on_no_punctuation_seconds", DEFAULT_ENDPOINTING_NO_PUNCTUATION_SECS)),
            "endpointing_number_secs": (
                pause("on_number_seconds", DEFAULT_ENDPOINTING_NUMBER_SECS)),
            "record_calls": bool(recording.get("enabled")),
            "imported": imported,
            "last_sync_at": fields.Datetime.now(),
        }
        return vals

    def _apply_remote_data(self, data):
        self.ensure_one()
        # Updates can return only the new version. Creation always needs an ID.
        if (not isinstance(data, dict) or not {"id", "version_id"}.intersection(data)
                or any(not isinstance(data[k], str) or not IDENTIFIER.fullmatch(data[k])
                       for k in ("id", "version_id") if k in data)
                or (not self.sid and "id" not in data)
                or (self.sid and data.get("id", self.sid) != self.sid)):
            raise ValidationError("Telnyx did not confirm the expected assistant.")
        self.with_context(skip_telnyx_ai_sync=True).write({
            "sid": data.get("id", self.sid),
            "version_id": data.get("version_id", self.version_id),
            "last_sync_at": fields.Datetime.now(),
        })

    def _push_remote(self, path):
        """POST the assistant payload, recovering from an unusable voice.

        The account-level default voice can point at a deleted custom
        voice, and an imported assistant carries whatever voice id Telnyx
        reported, which Telnyx itself may then reject. Retry once with a
        known-good voice instead of failing the whole synchronization.
        """
        self.ensure_one()
        settings = self.env["connect.settings"]
        # Without an explicit TeXML app, Telnyx can provision another
        # outbound voice profile and hit the account limit (10039).
        app = self.env["connect.telnyx.number"].get_number_app(create_if_missing=False)
        if not app.sid:
            raise ValidationError(translate(
                "Review and sync the Telnyx account to set up the Number Calls "
                "application before publishing an AI assistant."))
        self._ensure_summary_group()
        self._sync_transfer_tool()
        if self.sudo().structured_intake:
            self._ensure_intake_group()
        payload = self._remote_payload()
        payload["telephony_settings"]["default_texml_app_id"] = app.sid
        # Employee and protected assistants publish no insight group. Detach
        # the one from an earlier configuration, which omission would keep.
        payload.setdefault("insight_settings", {"insight_group_id": None})
        try:
            return self._unwrap(
                settings._telnyx_api_request("POST", path, payload=payload))
        except ValidationError as e:
            message = str(e)
            if "Voice" not in message or "not found" not in message:
                raise
            if payload.get("voice_settings", {}).get("voice") == DEFAULT_VOICE:
                raise
            logger.warning(
                "Telnyx rejected voice %s for assistant '%s', falling back "
                "to %s.", self.voice or "(account default)", self.name,
                DEFAULT_VOICE)
            payload["voice_settings"] = {
                "voice": DEFAULT_VOICE,
                "language_boost": None,
                "voice_speed": self.voice_speed or 1.0,
                "expressive_mode": False,
            }
            data = self._unwrap(
                settings._telnyx_api_request("POST", path, payload=payload))
            self.with_context(skip_telnyx_ai_sync=True).write({
                "voice": DEFAULT_VOICE,
                "language_boost": False,
                "expressive_mode": False,
            })
            settings.connect_notify(
                "Voice of the AI assistant '{}' was not available in Telnyx "
                "and was replaced with {}.".format(escape(self.name), DEFAULT_VOICE),
                title="AI Assistant Voice", warning=True, sticky=True)
            return data

    def _before_assistant_sync(self):
        """Check optional remote dependencies before updating transfer tools."""
        self.ensure_one()

    def _create_remote(self):
        self.ensure_one()
        self._before_assistant_sync()
        self._apply_remote_data(self._push_remote("ai/assistants"))

    def _update_remote(self):
        self.ensure_one()
        if not self.sid:
            return self._create_remote()
        self._before_assistant_sync()
        self._apply_remote_data(
            self._push_remote("ai/assistants/{}".format(self.sid)))

    @api.model_create_multi
    def create(self, vals_list):
        vals_list = [dict(vals) for vals in vals_list]
        for vals in vals_list:
            vals.setdefault("tool_token", secrets.token_urlsafe(32))
        records = super().create(vals_list)
        if (self.env.context.get("install_mode")
                or self.env.context.get("skip_telnyx_ai_sync")
                or not self.env["connect.settings"].sudo().get_param(
                    "telnyx_auto_sync"
                )):
            return records
        for rec in records:
            rec._create_remote()
        return records

    @api.model
    def _telnyx_remote_fields(self):
        return REMOTE_FIELDS

    def _check_published_settings(self, vals):
        # A write with the Telnyx ID mirrors or detaches the remote record.
        if "sid" in vals:
            return
        for name in PUBLISHED_REQUIRED:
            if (name in vals and not (vals[name] or "").strip()
                    and any(rec.sid and rec[name] for rec in self.sudo())):
                raise ValidationError(translate(
                    "Telnyx keeps the previous %s of a published assistant. "
                    "Choose another value instead of clearing it.",
                    self._fields[name].get_description(self.env, ["string"])["string"]))

    def write(self, vals):
        self._check_published_settings(vals)
        res = super().write(vals)
        if (self.env.context.get("skip_telnyx_ai_sync")
                or not self._telnyx_remote_fields().intersection(vals)
                or not self.env["connect.settings"].sudo().get_param(
                    "telnyx_auto_sync"
                )):
            return res
        for rec in self:
            # Archiving is local. Publishing rejects inactive messaging
            # assistants and would invalidate the reviewed version on restore.
            if set(vals) == {"active"} and rec._messaging_profile():
                continue
            rec._update_remote()
        return res

    def unlink(self):
        if self.env['connect.telnyx.scheduled_call'].sudo().search_count(
                [('assistant_id', 'in', self.ids)], limit=1):
            raise UserError('Resolve and remove linked scheduled events before deleting the assistant.')
        if (not self.env.context.get("skip_telnyx_ai_sync")
                and self.env["connect.settings"].sudo().get_param(
                    "telnyx_auto_sync"
                )):
            if len(self.filtered("sid")) > 1:
                raise UserError("Delete synchronized assistants one at a time.")
            for rec in self:
                if rec.sid:
                    # Recently Deleted assistants keep their shared tool links.
                    try:
                        result = self.env["connect.settings"]._telnyx_api_request(
                            "DELETE", "ai/assistants/{}".format(rec.sid)
                        )
                    except ValidationError as exc:
                        # The assistant may already be deleted in the portal.
                        if "HTTP 404" not in str(exc):
                            raise
                        continue
                    if has_errors(result):
                        raise ValidationError("Telnyx did not confirm assistant deletion.")
        return super().unlink()

    @api.model
    def _ensure_summary_group(self, instructions=None):
        settings = self.env["connect.settings"].sudo()
        insight_id = settings.get_param("telnyx_ai_summary_insight_id")
        group_id = settings.get_param("telnyx_ai_summary_group_id")
        if insight_id and group_id:
            return group_id
        api_url = settings.get_param("api_url")
        webhook = callback_url(api_url, "telnyx/webhook/assistant/insights")
        if not insight_id:
            # The caller passes the text when it was just edited: get_param
            # still serves the cached value inside that write.
            if instructions is None:
                instructions = settings.get_param(
                    "telnyx_ai_summary_instructions")
            insight = self._unwrap(settings._telnyx_api_request(
                "POST", "ai/conversations/insights", payload={
                    "name": "Odoo Connect Summary",
                    "instructions": (
                        instructions or DEFAULT_AI_SUMMARY_INSTRUCTIONS
                    ),
                }
            ))
            insight_id = self._created_resource_id(insight)
            settings.set_param("telnyx_ai_summary_insight_id", insight_id)
        if not group_id:
            group = self._unwrap(settings._telnyx_api_request(
                "POST", "ai/conversations/insight-groups", payload={
                    "name": "Odoo Connect Summary",
                    "description": "Conversation summaries synchronized to Odoo.",
                    "webhook": webhook,
                }
            ))
            group_id = self._created_resource_id(group)
            settings.set_param("telnyx_ai_summary_group_id", group_id)
        self._unwrap(settings._telnyx_api_request(
            "POST",
            "ai/conversations/insight-groups/{}/insights/{}/assign".format(
                group_id, insight_id
            ),
        ))
        intake_group = settings.get_param('telnyx_intake_group_id')
        if intake_group:
            self._unwrap(settings._telnyx_api_request(
                'POST', 'ai/conversations/insight-groups/%s/insights/%s/assign' % (intake_group, insight_id)))
        return group_id

    @api.model
    def sync(self):
        self._require_ai_admin()
        for rec in self.search([]):
            try:
                with self.env.cr.savepoint():
                    rec._update_remote()
            except Exception as e:
                if self.env.context.get("telnyx_switch_account"):
                    raise
                logger.warning(
                    "AI assistant '%s' (model %s) push failed: %s",
                    rec.name, rec.model or "default", e)
                self.env["connect.settings"].connect_notify(
                    "AI assistant '{}' could not be synchronized "
                    "(model '{}'): {}".format(
                        escape(rec.name), escape(rec.model or "default"), escape(str(e))),
                    title="AI Assistant Sync Warning", warning=True,
                    sticky=True)
        return True

    def action_push_to_telnyx(self):
        self._require_ai_admin()
        for rec in self:
            rec._update_remote()
        return True

    def action_rotate_tool_token(self):
        self._require_ai_admin()
        for rec in self:
            rec.sudo().with_context(skip_telnyx_ai_sync=True).tool_token = (
                secrets.token_urlsafe(32)
            )
            rec._update_remote()
        return True

    def _check_outbound_assistant(self, company):
        self.ensure_one()
        if self.receptionist_mode == 'employee':
            raise ValidationError('Employee assistants are available only on incoming employee calls.')
        profile = self._messaging_profile()
        if profile and profile.company_id != company:
            raise ValidationError('Choose an assistant in the calling company.')

    def action_call_with_assistant(self):
        self.ensure_one()
        self._require_ai_admin()
        return {
            "type": "ir.actions.act_window",
            "name": "Call with Assistant",
            "res_model": "connect.telnyx.ai_call_wizard",
            "view_mode": "form",
            "target": "new",
            "context": {"default_assistant": self.id},
        }

    def create_extension(self):
        self.ensure_one()
        self._require_ai_admin()
        return self.env["connect.telnyx.exten"].create_extension(
            self, self._name)

    @api.private
    def render(self, request=None, params=None):
        self.ensure_one()
        if not self.active:
            return '<Response><Hangup/></Response>'
        if not self.sid:
            return "<Response><Say>AI assistant is not synchronized.</Say></Response>"
        call = self.env['connect.call']._telnyx_call_for_sid((request or {}).get('CallSid'))
        if call._telnyx_route_company():
            if (self.receptionist_mode == 'personal' and self.manager
                    and not self.manager._telnyx_eligible_for_call(call)):
                return '<Response><Hangup/></Response>'
            if call.telnyx_ai_assistant and call.telnyx_ai_assistant != self:
                return '<Response><Hangup/></Response>'
            if not call.telnyx_ai_assistant:
                call.telnyx_ai_assistant = self
        response = VoiceResponse()
        self._append_texml_assistant(response)
        return response.to_xml()

    def _append_texml_assistant(self, response):
        if not self.active or not self.sid:
            return
        connect = Connect()
        connect.ai_assistant(self.sid, **self._briefing_attributes())
        response.append(connect)

    def _transfer_users(self):
        self.ensure_one()
        if self.receptionist_mode == "personal":
            return [(self.manager.name, self.manager)] if self.manager else []
        values = []
        for callflow in self.transfer_callflows:
            users = callflow.ring_users
            for user in users:
                label = callflow.name
                if len(users) > 1:
                    label = "{} - {}".format(callflow.name, user.name)
                values.append((label, user))
        return values

    def _transfer_targets(self, call=None):
        self.ensure_one()
        if self.keypad_acceptance or not self._has_transfer_configuration():
            return [], []
        targets = []
        unavailable = []
        seen = set()
        # Reserve part of the five-second variables webhook for Odoo work.
        deadline = monotonic() + 3
        if self.require_transfer_acceptance and not self._strict_transfer_ready():
            return [], []
        for label, user in self._transfer_users():
            if call and not user._telnyx_eligible_for_call(call):
                continue
            target = user._telnyx_transfer_target(
                check_registration=self.check_registration_before_transfer,
                deadline=deadline, company=call._telnyx_route_company() if call else None)
            if not target:
                unavailable.append(label)
                continue
            key = (label, target["to"])
            if key in seen:
                continue
            seen.add(key)
            targets.append({"name": label, "to": target["to"]})
        return targets, unavailable

    @api.model
    def _strict_partner_match(self, phone, company=None):
        Partner = self.env["res.partner"].sudo()
        if not phone:
            return Partner, 0
        found = find_partner_matches(Partner, phone, (company or self.env.company).country_id.code, company)
        return (found if len(found) == 1 else Partner), len(found)

    def _language_values(self, partner=None):
        self.ensure_one()
        fallback = self.default_lang
        if not fallback:
            fallback = self.env["res.lang"].sudo().search([
                ("code", "=", self.env.user.lang or "en_US")
            ], limit=1)
        language_code = fallback.code or self.env.user.lang or "en_US"
        source = "agent"
        switch_allowed = self.language_mode != "fixed"
        if (self.language_mode == "contact" and partner
                and partner.lang):
            language_code = partner.lang
            source = "contact"
        elif self.language_mode == "automatic":
            source = "automatic"
        language = self.env["res.lang"].sudo().search([
            ("code", "=", language_code)
        ], limit=1)
        bcp47 = language_code.replace("_", "-")
        return {
            "conversation_language": bcp47,
            "conversation_language_code": bcp47.split("-", 1)[0].lower(),
            "conversation_language_name": language.name or bcp47,
            "conversation_language_source": source,
            "language_switch_allowed": switch_allowed,
        }

    def _initial_greeting(self, partner=None, language_code=None, fallback_user=None):
        self.ensure_one()
        language_code = language_code or self.env.user.lang or "en_US"
        localized_env = self.with_context(lang=language_code).env
        # The display name of a company contact starts with the company.
        customer_name = partner and (partner.name or partner.display_name)
        if fallback_user:
            if partner:
                return translate(
                    "Hello, %(customer_name)s. I'm %(user_name)s's personal AI assistant. "
                    "What are you calling about today?",
                    customer_name=customer_name, user_name=fallback_user.name,
                )
            return translate(
                "Hello, I'm %(user_name)s's personal AI assistant. "
                "What are you calling about today?",
                user_name=fallback_user.name,
            )
        language_base = language_code.replace("-", "_").split("_", 1)[0]
        if partner:
            # Keep translatable strings literal so Odoo's extractor catalogs them.
            localized = translate(
                "Hello, %(customer_name)s. Am I speaking with "
                "%(customer_name)s? I can register your request or connect "
                "you with a colleague. Before I do, could you briefly tell "
                "me what you are calling about?",
                customer_name=customer_name,
            )
            source = CONTACT_GREETING % {
                "customer_name": customer_name,
            }
            if language_base != "en" and localized == source:
                return self.greeting or DEFAULT_GREETING
            return localized
        # An edited greeting is written in the agent language. Translations
        # replace only the standard text or serve another language.
        if (self.greeting and self.greeting != DEFAULT_GREETING
                and language_code == self.default_lang.code):
            return self.greeting
        localized = translate(
            "Hello! I can register your request or connect you with a "
            "colleague. Before I do, could you briefly tell me what you are "
            "calling about?"
        )
        if language_base != "en" and localized != DEFAULT_GREETING:
            return localized
        return self.greeting or localized

    def _partner_values(self, partner, match_count=None, fallback_user=None):
        self.ensure_one()
        language_values = self._language_values(partner)
        if self.keypad_acceptance:
            language_values["odoo_keypad_choices"] = "none"
        if self.sudo().callback_employee:
            language_values["odoo_now_utc"] = fields.Datetime.now().isoformat() + "Z"
        language_code = language_values["conversation_language"].replace(
            "-", "_"
        )
        language_values["personal_assistant_fallback"] = bool(fallback_user)
        if not partner:
            count = match_count or 0
            values = {
                "found": False,
                "ambiguous": count > 1,
                "match_count": count,
                "customer_name": "",
                "customer_email": "",
                "customer_language": "",
            }
            values.update(language_values)
            values["odoo_initial_greeting"] = self._initial_greeting(
                language_code=language_code, fallback_user=fallback_user)
            return values
        values = {
            "found": True,
            "ambiguous": False,
            "match_count": 1,
            "identity_confirmation_required": True,
            "partner_id": partner.id,
            "customer_name": partner.name or partner.display_name,
            "company_name": partner.parent_id.display_name or (
                partner.display_name if partner.is_company else ""
            ),
            "email": partner.email or "",
            "language": partner.lang or "",
            "customer_email": partner.email or "",
            "customer_language": partner.lang or "",
        }
        values.update(language_values)
        values["odoo_initial_greeting"] = self._initial_greeting(
            partner=partner, language_code=language_code, fallback_user=fallback_user)
        return values

    def _tool_phone(self, payload, call_control_id):
        if payload.get("phone") or not call_control_id:
            return payload.get("phone") or ""
        channel = self.env["connect.channel"].sudo().search(
            [("sid", "=", call_control_id)], limit=1)
        if (channel.call.direction == "outgoing"
                or channel.technical_direction == "outbound-api"):
            return channel.call.called or channel.called
        return channel.call.caller or channel.caller

    def _call_partner_match(self, phone, call):
        """A reassigned number must not switch customers during a live call."""
        company = call._telnyx_route_company()
        partner, count = self._strict_partner_match(phone, company)
        # An administrator can pick one of several contacts sharing the dialed
        # number. Keep that choice while the contact still owns the number.
        if count > 1 and company and call.direction == "outgoing" and call.partner:
            matches = find_partner_matches(
                self.env["res.partner"].sudo(), phone, company.country_id.code, company)
            if call.partner in matches:
                return matches.browse(call.partner.id), 1, False
        if partner and call.partner and partner != call.partner:
            return self.env["res.partner"].sudo(), 0, True
        return partner, count, False

    def _resolve_partner_match(self, payload, call_control_id=None):
        self.ensure_one()
        call = self.env['connect.call']._telnyx_call_for_sid(call_control_id)
        return self._call_partner_match(self._tool_phone(payload, call_control_id), call)[:2]

    def _resolve_partner(self, payload, call_control_id=None):
        return self._resolve_partner_match(payload, call_control_id)[0]

    def _execute_tool(self, tool_name, payload, call_control_id=None):
        self.ensure_one()
        allowed = {
            "register_call_request", "lookup_contact", "add_contact_note",
            "upsert_crm_lead", "upsert_helpdesk_ticket",
        }
        if tool_name not in allowed:
            raise ValidationError("Unknown AI assistant tool.")
        if (tool_name in ("lookup_contact", "add_contact_note")
                and not self.enable_contact_tools):
            raise ValidationError("Contact tools are disabled.")
        call = self.env["connect.call"].sudo()._telnyx_call_for_sid(call_control_id)
        if self.receptionist_mode == "personal" and self.share_for_unanswered_calls:
            if not call or call.telnyx_ai_assistant != self:
                return {"ok": False, "error": "call_not_found"}
        company = call._telnyx_route_company()
        if company:
            if call.telnyx_ai_assistant != self:
                return {"ok": False, "error": "call_not_found"}
            self = self.sudo().with_context(allowed_company_ids=[company.id], connect_scoped_call=True)
        callback = tool_name == "register_call_request" and payload.get("callback_requested") is True
        if callback and not self.sudo().callback_employee:
            return {"ok": False, "error": "callbacks_disabled"}
        if call.telnyx_ai_fallback_company:
            if call.telnyx_ai_assistant != self or not call.telnyx_ai_fallback_user:
                return {"ok": False, "error": "call_not_found"}
            # The caller and recipient come from the handoff, never the model's arguments.
            phone = call.caller
        else:
            phone = self._tool_phone({} if callback else payload, call_control_id)
        partner, match_count, conflict = self._call_partner_match(phone, call)
        if conflict and tool_name in ("upsert_crm_lead", "upsert_helpdesk_ticket"):
            return {"ok": False, "error": "company_record_required"}
        if tool_name == "register_call_request":
            if not call:
                return {"ok": False, "error": "call_not_found"}
            if (any(not isinstance(payload.get(key, ""), str)
                    for key in ("title", "summary", "requested_action", "callback_at"))
                    or type(payload.get("callback_requested", False)) is not bool
                    or (payload.get("callback_at") and not callback)):
                raise ValidationError("Invalid callback or request details.")
            title = (payload.get("title") or "").strip()[:255]
            summary = (payload.get("summary") or "").strip()
            requested_action = (
                payload.get("requested_action") or "").strip()
            if not title or not summary:
                raise ValidationError("A request title and summary are required.")
            if len(summary) + len(requested_action) > 8000:
                raise ValidationError("The registered request is too long.")
            result = {"ok": True, "call_id": call.id}
            if callback:
                if not company or call.telnyx_ai_assistant != self:
                    return {"ok": False, "error": "call_not_found"}
                with self.env.cr.savepoint():
                    assigned, created = self.env["connect.telnyx.callback"]._from_assistant(
                        self.sudo(), call, title, "\n".join(filter(None, [summary, requested_action])),
                        payload.get("callback_at"))
                result.update(callback_assigned=bool(assigned.deadline), callback_requested=True)
                if not created:
                    return result
            # Odoo escapes a plain string body. Markup keeps the layout and
            # still escapes the text supplied by the model.
            body = Markup("<strong>{}</strong><br/>{}").format(title, summary)
            if requested_action:
                body += Markup("<br/><strong>Requested action:</strong> {}").format(
                    requested_action)
            call._post_voice_note(tool_name, call, body)
            if partner and not call.partner:
                call.sudo().partner = partner
            return result
        if tool_name == "lookup_contact":
            return self._partner_values(
                partner, match_count=match_count, fallback_user=call.telnyx_ai_fallback_user)
        note = (payload.get("note") or "").strip()
        if len(note) > 4000:
            raise ValidationError("Tool note is too long.")
        if tool_name == "add_contact_note":
            if not partner or (company and partner.company_id != company):
                return {"ok": False, "error": "contact_not_found"}
            if not note:
                raise ValidationError("A note is required.")
            call._post_voice_note(tool_name, partner, escape(note))
            return {"ok": True, "partner_id": partner.id}
        title = (payload.get("title") or "").strip()[:255]
        if not title:
            raise ValidationError("A title is required.")
        if tool_name == "upsert_crm_lead":
            if not self._crm_tool_available():
                return {"ok": False, "error": "crm_not_available"}
            Lead = self.env["crm.lead"].sudo()
            lead = Lead.get_lead_by_number(phone) if phone else Lead
            # Unscoped calls also use the newest open phone match. A later
            # lead must not receive notes from a different case or contact.
            if ((company and lead and lead.company_id != company)
                    or (call and call.lead and call.lead != lead)
                    or (lead and lead.partner_id and (
                        (partner and lead.partner_id != partner)
                        or (call and call.partner and lead.partner_id != call.partner)))):
                return {"ok": False, "error": "company_record_required"}
            # The CRM bridge only binds routed calls. Without a binding,
            # both phone columns and both international formats must agree.
            if not company and lead and call and not call.lead:
                numbers = [phone, phone.lstrip('+')]
                if Lead.search_count([
                    ('company_id', 'in', [False, Lead.env.company.id]), ('active', '=', True),
                    '|', ('stage_id', '=', False), ('stage_id.is_won', '=', False),
                    '|', ('phone_normalized', 'in', numbers), ('mobile_normalized', 'in', numbers),
                ], limit=2) > 1:
                    return {"ok": False, "error": "company_record_required"}
            if not lead:
                lead = Lead.create({
                    "name": title,
                    "phone": phone,
                    "partner_id": partner.id if partner else False,
                    **({"company_id": company.id, "user_id": False} if company else {}),
                })
            if note:
                call._post_voice_note(tool_name, lead, escape(note))
            return {"ok": True, "lead_id": lead.id}
        if not self._helpdesk_tool_available():
            return {"ok": False, "error": "helpdesk_not_available"}
        Ticket = self.env["helpdesk.ticket"].sudo()
        ticket = Ticket.get_ticket_by_number(phone) if phone else Ticket
        # Phone lookup picks the newest open ticket. A shared switchboard
        # must not move this call's notes to another customer or case.
        if ((company and ticket and ticket.company_id != company)
                or (call and call.ticket and call.ticket != ticket)
                or (ticket and ticket.partner_id and (
                    (partner and ticket.partner_id != partner)
                    or (call and call.partner and ticket.partner_id != call.partner)))):
            return {"ok": False, "error": "company_record_required"}
        if not ticket:
            values = {}
            if company:
                team = Ticket._connect_routing_team(company)
                if not team:
                    return {"ok": False, "error": "company_team_required"}
                values.update(team_id=team.id, user_id=False)
            ticket = Ticket.create({
                **values,
                "name": title,
                "partner_id": partner.id if partner else False,
                "partner_phone": phone,
            })
        # Pin the first successful result before another case can become
        # the newest phone match on a retry of the same tool.
        if call and not call.ticket:
            call.ticket = ticket
        if note:
            call._post_voice_note(tool_name, ticket, escape(note))
        return {"ok": True, "ticket_id": ticket.id}
