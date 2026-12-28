# -*- coding: utf-8 -*-
import base64
import hashlib
import json
import logging
import re
from urllib.parse import quote, urljoin
from datetime import timedelta

from markupsafe import escape
import phonenumbers
import requests
from babel.core import Locale, UnknownLocaleError

from odoo import fields, models, api, release
from odoo.exceptions import AccessError, UserError, ValidationError
from telnyx import Telnyx

from .utils import callback_url, has_errors
from odoo.addons.connect.models.call import CALL_END_STATUSES
from odoo.addons.connect.models.settings import debug
from odoo.addons.connect.models.shared_defaults import install_column_defaults

logger = logging.getLogger(__name__)

MAX_EXTEN_LEN = 4

TELNYX_PROTECTED_FIELDS = [
    "display_telnyx_api_key",
    "display_telnyx_meta_access_token",
]

TELNYX_API_BASE = "https://api.telnyx.com/v2/"
TELNYX_SYSTEM_VOICE_DEFAULT = "Polly.Joanna"
# Instructions of the Telnyx conversation insight that produces the AI call
# summary written back into the ledger.
DEFAULT_AI_SUMMARY_INSTRUCTIONS = (
    "Summarize this conversation in 2-3 factual sentences. "
    "Include the request, outcome, and follow-up actions."
)
TELNYX_BASIC_VOICES = [
    {
        "id": "man", "name": "Man", "provider": "basic",
        "language": "en-US", "gender": "Male",
    },
    {
        "id": "woman", "name": "Woman", "provider": "basic",
        "language": "en-US", "gender": "Female",
    },
    {
        "id": "alice", "name": "Alice", "provider": "basic",
        "language": "en-US", "gender": "Female",
    },
    {
        "id": TELNYX_SYSTEM_VOICE_DEFAULT, "name": "Joanna",
        "provider": "aws", "language": "en-US", "gender": "Female",
    },
]
# Speed is not a shared Telnyx TTS parameter: every provider that supports
# it names the key inside its own object and the others reject an unknown
# field, so a sample is generated with the speed only where it exists.
TELNYX_VOICE_SPEED_PARAMS = {
    "telnyx": ("telnyx", "voice_speed"),
    "rime": ("rime", "voice_speed"),
    "minimax": ("minimax", "speed"),
}
TELNYX_VOICE_SAMPLE_TEXT = (
    "Hello! This is how the selected Telnyx voice sounds."
)
# The sample is synthesized while the administrator waits for the form, so
# it stays short enough to answer inside the normal API timeout.
MAX_VOICE_SAMPLE_CHARS = 200
TELNYX_PROVIDER_LABELS = {
    "aws": "Amazon Web Services",
    "azure": "Microsoft Azure",
    "basic": "Telnyx Basic",
    "elevenlabs": "ElevenLabs",
    "fishaudio": "Fish Audio",
    "humain": "Humain",
    "inworld": "Inworld",
    "minimax": "MiniMax",
    "resemble": "Resemble AI",
    "rime": "Rime",
    "telnyx": "Telnyx",
    "xai": "xAI",
}


def _carrier_texts(item):
    """Flatten the JSON:API, FastAPI and plain error shapes of the Telnyx API."""
    if isinstance(item, (list, tuple)):
        for value in item:
            yield from _carrier_texts(value)
    elif isinstance(item, dict):
        text = next((item[key] for key in ('detail', 'message', 'msg', 'title', 'error') if item.get(key)), None)
        if text is None:
            for key, value in item.items():
                for line in _carrier_texts(value):
                    yield '{}: {}'.format(key, line)
            return
        source = item.get('source')
        place = source.get('pointer') if isinstance(source, dict) else None
        if not place and isinstance(item.get('loc'), list):
            place = '.'.join(map(str, item['loc']))
        notes = ', '.join(str(note) for note in (item.get('code'), place) if note and note != '/')
        title = item.get('title')
        for line in _carrier_texts(text):
            # Callers recognize some errors by the title, which the detail can omit.
            if isinstance(title, str) and title.casefold() not in line.casefold():
                line = '{}: {}'.format(title, line)
            yield '{} ({})'.format(line, notes) if notes else line
    elif item not in (None, ''):
        yield str(item).strip()


def carrier_detail(errors, secret=None):
    """Readable carrier errors, without credentials and phone numbers."""
    text = '; '.join(dict.fromkeys(line for line in _carrier_texts(errors) if line))
    if secret:
        text = text.replace(secret, '***')
    text = re.sub(r'\bKEY[0-9A-Za-z_-]{8,}|\bBearer\s+\S+', '***', text)
    # A provider ID can hold more digits than any phone number.
    text = re.sub(r'(?<![\w-])(?:\+[0-9](?:[ ().-]{0,2}[0-9]){6,14}|[0-9]{10,15})(?![\w-])', '***', text)
    return text[:500]


def format_connect_response(text):
    body = getattr(text, 'body', None)
    if isinstance(body, dict):
        # The SDK prints the whole response body as a Python dictionary.
        detail = carrier_detail(
            body.get('errors') or body.get('detail') or body.get('message') or body.get('error'))
        if detail:
            return 'Telnyx API returned HTTP {}: {}'.format(getattr(text, 'status_code', None) or 'error', detail)
    if not isinstance(text, str):
        text = str(text)
    symbol_pattern = re.compile(r"(\x08.)|\x08")
    text = symbol_pattern.sub("", text)
    color_pattern = re.compile(r"\x1b\[[\d;]+m")
    text = color_pattern.sub("", text)
    return text


def strip_number(number):
    """Strip number formatting"""
    if not isinstance(number, str):
        return number
    pattern = r"[\s\(\)\-\+]"
    return re.sub(pattern, "", number).lstrip("0")


class Settings(models.Model):
    _inherit = "connect.settings"

    def init(self):
        super().init()
        install_column_defaults(self, (
            'telnyx_recording_policy', 'telnyx_system_voice_language', 'telnyx_system_voice_provider',
            'telnyx_system_voice', 'telnyx_ai_summary_instructions',
        ))

    # Never grant this to connect.group_webhook: the webhook user is the
    # identity of all public webhook controllers, and get_param() returns
    # groups-restricted fields to group members (ADR-025).
    telnyx_api_key = fields.Char(groups="base.group_erp_manager")
    telnyx_meta_access_token = fields.Char(groups="base.group_system", copy=False)
    display_telnyx_meta_access_token = fields.Char(
        string="Meta call permission token", groups="base.group_system", copy=False)
    telnyx_meta_version = fields.Char(
        string="Meta Graph API version", default="v23.0", groups="base.group_system")
    display_telnyx_api_key = fields.Char(string="Telnyx API Key")
    # The Ed25519 public key from Mission Control used to verify webhook
    # signatures. Not a secret.
    telnyx_public_key = fields.Char(string="Telnyx Public Key")
    # TeXML Account SID (the Telnyx account/user ID from Mission Control).
    # Required for the TeXML REST originate API; Telnyx has no discovery
    # endpoint for it (ADR-032).
    telnyx_account_sid = fields.Char(string="Telnyx Account SID")
    telnyx_messaging_profile_id = fields.Char(readonly=True)
    telnyx_outbound_voice_profile_id = fields.Char(readonly=True)
    telnyx_outbound_destinations = fields.Char(
        string='Outbound Destinations',
        help="Comma separated ISO country codes Telnyx is allowed to place "
             "calls to, for example PL, DE, US. Saved straight onto the "
             "outbound voice profile: a country missing here has its calls "
             "rejected by Telnyx before Odoo sees them. Leave empty to "
             "allow every destination.")
    telnyx_ai_summary_insight_id = fields.Char(readonly=True)
    telnyx_ai_summary_group_id = fields.Char(readonly=True)
    telnyx_ai_summary_instructions = fields.Text(
        string="AI Summary Instructions",
        required=True,
        default=DEFAULT_AI_SUMMARY_INSTRUCTIONS,
        help="Prompt of the Telnyx conversation insight that summarizes AI "
             "assistant calls. Saving a new text drops the current insight in "
             "Telnyx and recreates it, so past summaries keep the wording "
             "they were generated with.",
    )
    telnyx_balance = fields.Char(readonly=True, groups='connect.group_admin')
    telnyx_auto_sync = fields.Boolean(default=False)
    telnyx_verify_requests = fields.Boolean(
        default=True, string="Verify Telnyx Requests"
    )
    telnyx_recording_policy = fields.Selection([
        ('legacy', 'Use route settings'), ('off', 'Off'),
        ('mandatory', 'Mandatory'), ('user', 'Operator choice'),
    ], required=True, default='legacy', string='Conversation recording',
       help='Applies to Connect-generated Telnyx conversations. Voicemail, custom TeXML '
            'and AI assistants have separate settings. Operator choice requires signed webhooks.')
    telnyx_fetch_call_prices = fields.Boolean(
        default=False,
        string="Fetch Call Prices",
        help="Enable fetching call costs from Telnyx detail records after call completion."
    )
    telnyx_system_voice_language = fields.Selection(
        selection="_get_telnyx_voice_language_selection",
        default="en-US",
        required=True,
        string="System Voice Language",
        help="Language used to filter the Telnyx system voice catalog.",
    )
    telnyx_system_voice_provider = fields.Selection(
        selection="_get_telnyx_voice_provider_selection",
        default="aws",
        required=True,
        string="System Voice Provider",
        help="Provider used to filter the Telnyx system voice catalog.",
    )
    telnyx_system_voice = fields.Char(
        default=TELNYX_SYSTEM_VOICE_DEFAULT,
        required=True,
        string="System Voice",
        help="Voice added to every Telnyx TeXML Say without its own voice. "
             "Refresh the catalog after adding voices in Telnyx.",
    )
    telnyx_tts_voices = fields.Text(readonly=True)

    @api.model
    def _get_cached_telnyx_voices(self, include_basic=True):
        """Return a normalized, de-duplicated catalog without a live call.

        The basic TeXML voices belong to the `<Say>` contract only; an AI
        assistant cannot speak with them, so its selector asks for the
        catalog without them.
        """
        settings = self.sudo().search([], limit=1)
        try:
            voices = json.loads(settings.telnyx_tts_voices or "[]")
        except (TypeError, ValueError):
            voices = []
        if not isinstance(voices, list):
            voices = []
        catalog = {}
        basic = TELNYX_BASIC_VOICES if include_basic else []
        for voice in basic + voices:
            if not isinstance(voice, dict):
                continue
            voice_id = voice.get("id") or voice.get("voice_id")
            if not voice_id:
                continue
            catalog[voice_id] = {
                "id": voice_id,
                "name": voice.get("name") or voice_id,
                "provider": (voice.get("provider") or "").lower(),
                "language": voice.get("language") or "",
                "gender": voice.get("gender") or "",
            }
        return list(catalog.values())

    @api.model
    def _get_telnyx_voice_language_selection(self):
        languages = {
            voice["language"] for voice in self._get_cached_telnyx_voices()
            if voice["language"]
        }
        settings = self.sudo().search([], limit=1)
        current = settings.telnyx_system_voice_language if settings else False
        if current:
            languages.add(current)
        return sorted(
            ((language, self._get_telnyx_language_label(language))
             for language in languages),
            key=lambda item: item[1],
        )

    @api.model
    def _get_telnyx_voice_provider_selection(self):
        providers = {
            voice["provider"] for voice in self._get_cached_telnyx_voices()
            if voice["provider"]
        }
        settings = self.sudo().search([], limit=1)
        current = settings.telnyx_system_voice_provider if settings else False
        if current:
            providers.add(current)
        return sorted(
            ((provider, self._get_telnyx_provider_label(provider))
             for provider in providers),
            key=lambda item: item[1],
        )

    @api.model
    def _get_telnyx_language_label(self, language):
        try:
            name = Locale.parse(language, sep="-").get_display_name("en")
        except (UnknownLocaleError, ValueError):
            name = language
        if name == language:
            return language
        return "{} ({})".format(name.title(), language)

    @api.model
    def _get_telnyx_provider_label(self, provider):
        return TELNYX_PROVIDER_LABELS.get(
            provider, provider.replace("_", " ").title())

    @api.model
    def _format_telnyx_voice_option(self, voice):
        details = [voice.get("gender"), voice["id"]]
        return {
            "value": voice["id"],
            "label": voice.get("name") or voice["id"],
            "details": " - ".join(value for value in details if value),
        }

    @api.model
    def telnyx_get_voice_options(self, language, provider, search="",
                                 limit=80, include_basic=True):
        """Return a small readable subset for the voice autocomplete.

        Telnyx reports no language for some account-scoped voices, such as
        a cloned one. Those match every filter instead of disappearing from
        the catalog, which is the only way they stay selectable at all.
        """
        if not language or not provider:
            return []
        search = (search or "").strip().lower()
        limit = min(max(int(limit or 80), 1), 100)
        matches = []
        for voice in self._get_cached_telnyx_voices(
                include_basic=include_basic):
            if voice["language"] and voice["language"] != language:
                continue
            if voice["provider"] and voice["provider"] != provider:
                continue
            haystack = "{} {} {}".format(
                voice.get("name", ""), voice["id"], voice.get("gender", "")
            ).lower()
            if search and search not in haystack:
                continue
            matches.append(voice)
        matches.sort(key=lambda voice: (
            (voice.get("name") or "").lower(), voice["id"].lower()))
        return [
            self._format_telnyx_voice_option(voice)
            for voice in matches[:limit]
        ]

    @api.model
    def telnyx_get_voice_label(self, voice_id):
        for voice in self._get_cached_telnyx_voices():
            if voice["id"] == voice_id:
                return self._format_telnyx_voice_option(voice)
        return {
            "value": voice_id or "",
            "label": voice_id or "",
            "details": voice_id or "",
        }

    @api.model
    def _telnyx_voice_provider(self, voice_id):
        """Provider key of a catalog voice, or the one implied by its id."""
        for voice in self._get_cached_telnyx_voices():
            if voice["id"] == voice_id:
                if voice["provider"]:
                    return voice["provider"]
                break
        prefix = (voice_id or "").split(".")[0].lower()
        return prefix if prefix in TELNYX_PROVIDER_LABELS else ""

    @api.model
    def _telnyx_voice_sample(self, voice, text=None, voice_speed=1.0):
        """Return base64 audio of a short sample spoken by ``voice``.

        Telnyx validates the voice, the speed and the provider combination
        on this endpoint exactly as it does when an AI assistant synthesizes
        its greeting, so an unusable pair is reported while the form is open
        instead of ending every call with a greeting error.
        """
        if not voice:
            raise ValidationError("Select a voice first.")
        payload = {
            "voice": voice,
            "text": (text or TELNYX_VOICE_SAMPLE_TEXT)[
                :MAX_VOICE_SAMPLE_CHARS],
            # For Ultra, base64_output contains headerless PCM. The binary
            # response is MP3 and can also be reused by generated sounds.
            "output_type": ("binary_output" if voice.lower().startswith("telnyx.ultra.")
                            else "base64_output"),
        }
        speed_param = TELNYX_VOICE_SPEED_PARAMS.get(
            self._telnyx_voice_provider(voice))
        if speed_param and voice_speed:
            payload[speed_param[0]] = {speed_param[1]: voice_speed}
        response = self._telnyx_api_request(
            "POST", "text-to-speech/speech", payload=payload, timeout=30)
        audio = (response or {}).get("base64_audio")
        if not audio:
            raise ValidationError(
                "Telnyx returned no audio for voice {}.".format(voice))
        return {"audio": audio, "voice": voice}

    @api.model
    def telnyx_preview_voice(self, voice, voice_speed=1.0, text=None):
        """Play a sample of the system voice from the settings form.

        The model ACL does not protect a method call: `call_kw` only refuses
        private names, so any authenticated session could otherwise spend
        Telnyx text-to-speech credit here. The group is therefore checked in
        the method itself, and only server-side `sudo()` code is exempt.
        """
        if not self.env.su and not self.env.user.has_group(
                "connect.group_admin"):
            raise AccessError(
                "Only Connect administrators can preview a voice.")
        return self._telnyx_voice_sample(voice, text, voice_speed)

    @api.onchange(
        "telnyx_system_voice_language", "telnyx_system_voice_provider")
    def _onchange_telnyx_system_voice_filters(self):
        if not self.telnyx_system_voice:
            return
        voice = next((
            item for item in self._get_cached_telnyx_voices()
            if item["id"] == self.telnyx_system_voice
        ), None)
        if (not voice
                or (voice["language"]
                    and voice["language"] != self.telnyx_system_voice_language)
                or (voice["provider"]
                    and voice["provider"]
                    != self.telnyx_system_voice_provider)):
            self.telnyx_system_voice = False

    @api.model
    def _sync_telnyx_tts_voices(self):
        """Cache the current account catalog used by System Voice."""
        response = self._telnyx_api_request("GET", "text-to-speech/voices")
        voices = response.get("voices") or response.get("data") or []
        if not isinstance(voices, list):
            voices = []
        normalized = []
        for voice in voices:
            if not isinstance(voice, dict):
                continue
            voice_id = voice.get("id") or voice.get("voice_id")
            if not voice_id:
                continue
            normalized.append({
                "id": voice_id,
                "name": voice.get("name"),
                "provider": (voice.get("provider") or "").lower(),
                "language": voice.get("language"),
                "gender": voice.get("gender"),
            })
        self.sudo().set_param(
            "telnyx_tts_voices", json.dumps(normalized, sort_keys=True))
        return normalized

    def telnyx_sync_tts_voices(self):
        # Model ACLs do not protect a public method that uses sudo().
        self._telnyx_require_admin()
        self._sync_telnyx_tts_voices()
        action = self.env.ref("connect_telnyx.telnyx_settings_action")
        cache_key = fields.Datetime.now().strftime("%Y%m%d%H%M%S%f")
        return {
            "type": "ir.actions.act_url",
            "url": "/web?telnyx_voices={}#action={}".format(
                cache_key, action.id),
            "target": "self",
        }

    @api.model
    @api.private
    def telnyx_apply_system_voice(self, content):
        from .texml_response import apply_say_voice

        voice = self.sudo().get_param(
            "telnyx_system_voice", TELNYX_SYSTEM_VOICE_DEFAULT)
        return apply_say_voice(content, voice)

    @api.model
    @api.private
    def get_telnyx_client(self):
        self._telnyx_check_binding(required=False)
        # connect.settings is admin-only; credentials are read with sudo()
        # below, so no caller-level model access check is needed here.
        api_key = self.sudo().get_param("telnyx_api_key")
        if not api_key:
            raise ValidationError("Set Telnyx API key first!")
        public_key = self.sudo().get_param("telnyx_public_key")
        return Telnyx(api_key=api_key, public_key=public_key or None)

    @api.model
    def _telnyx_auto_record(self, route, policy=None):
        policy = policy or self.sudo().get_param('telnyx_recording_policy') or 'legacy'
        return bool(route) if policy == 'legacy' else policy == 'mandatory'

    @api.model
    def _telnyx_dial_recording(self, route, mode='record-from-answer-dual', policy=None, *, parent=None):
        if parent:
            parent = parent.sudo()
            policy = parent.telnyx_capture_policy or policy
        if not self._telnyx_auto_record(route, policy):
            return {}
        attrs = {
            'record': mode,
            'recordingStatusCallback': callback_url(self.get_param('api_url'), 'telnyx/webhook/recordingstatus'),
        }
        # Child channels inherit the parent's redaction scope, including
        # when settings change between Dial attempts on the same call.
        scope = (parent.telnyx_redaction_scope if parent and parent.telnyx_capture_policy
                 else (parent and parent.telnyx_redaction_scope) or self._redaction())
        if scope:
            attrs['recordingRedaction'] = scope
            if parent and not parent.telnyx_redaction_scope:
                parent.telnyx_redaction_scope = scope
        if mode != 'record-from-start':
            attrs['recordingStatusCallbackEvent'] = 'in-progress completed absent'
        return attrs

    @api.model
    def _telnyx_confirm_ended(self, sid, started):
        # Time only determines when to reconcile. Never infer hangup from
        # elapsed time, an expired credential or a missing call record.
        limit = int(self.get_param('call_duration_limit') or 7200)
        if not sid or not started or started + timedelta(seconds=limit + 60) > fields.Datetime.now():
            return False
        account = self.get_param('telnyx_account_sid')
        if not account or self._telnyx_binding_state() != 'ready':
            return False
        try:
            result = self._telnyx_api_request(
                'GET', 'texml/Accounts/%s/Calls/%s' % (quote(account, safe=''), quote(sid, safe='')), timeout=3)
        except UserError:
            return False
        data = result.get('data', result) if not has_errors(result) else None
        return (isinstance(data, dict) and data.get('account_sid') == account
                and data.get('sid') == sid and data.get('status') in CALL_END_STATUSES)

    @api.model
    def _telnyx_api_request(self, method, path, payload=None, params=None,
                            timeout=20, form=False, idempotency_key=None, allow_missing=False,
                            *, api_key=None):
        """Call Telnyx v2 endpoints not consistently exposed by SDK releases.

        The account key never appears in error messages or debug output.  The
        returned value is the decoded JSON body; callers normalize the few
        endpoints that wrap their result in ``data`` themselves. Binary TTS
        responses are normalized to the same base64_audio key as JSON TTS.
        """
        if method.upper() not in ('GET', 'HEAD'):
            provisioning = path.lstrip('/').startswith((
                'phone_numbers', 'number_orders', 'number_reservations', 'porting_orders', 'portability_checks',
                'advanced_orders', 'messaging_profiles', 'verifications/',
                'texml_applications', 'ai/', 'requirement_groups', 'documents', 'addresses',
                'whatsapp/', 'credential_connections', 'telephony_credentials', 'outbound_voice_profiles',
                'external_requirements', 'number_order_phone_numbers', 'sub_number_orders', 'comments'))
            self._telnyx_check_binding(required=provisioning)
        if api_key is None:
            api_key = self.sudo().get_param("telnyx_api_key")
        elif method.upper() != "GET":
            raise ValidationError("Account previews are read-only.")
        if not api_key:
            raise ValidationError("Set Telnyx API key first!")
        binary_speech = (path.lstrip("/") == "text-to-speech/speech"
                         and method.upper() == "POST"
                         and (payload or {}).get("output_type") == "binary_output")
        url = urljoin(TELNYX_API_BASE, path.lstrip("/"))
        if not url.startswith(TELNYX_API_BASE):
            raise ValidationError("Expected a Telnyx API path.")
        try:
            response = requests.request(
                method.upper(), url,
                headers={
                    "Authorization": "Bearer {}".format(api_key),
                    "Accept": "*/*" if binary_speech else "application/json",
                    **({"Idempotency-Key": idempotency_key} if idempotency_key else {}),
                    "Content-Type": "application/x-www-form-urlencoded" if form else "application/json",
                },
                **({'data': payload} if form else {'json': payload}),
                params=params,
                timeout=timeout,
                allow_redirects=False,
            )
        except (requests.RequestException, ValueError) as exc:
            # The original text can quote the Authorization header or phone numbers in the URL.
            raise ValidationError(
                "Telnyx API request failed: {}".format(type(exc).__name__)
            ) from None
        if 300 <= response.status_code < 400:
            raise ValidationError("Unexpected redirect from the Telnyx API.")
        if allow_missing and method.upper() == 'GET' and response.status_code == 404:
            return None
        if response.status_code >= 400:
            try:
                body = response.json()
                detail = (
                    body.get("errors") or body.get("detail")
                    or body.get("message") or body.get("error")
                ) if isinstance(body, dict) else None
            except ValueError:
                detail = None
            detail = carrier_detail(detail, api_key)
            raise ValidationError(
                "Telnyx API returned HTTP {}{}".format(
                    response.status_code,
                    ": {}".format(detail) if detail else "",
                )
            )
        if response.status_code == 204 or not response.content:
            return {}
        if binary_speech:
            mime = response.headers.get("Content-Type", "").partition(";")[0].strip().lower()
            if mime not in ("audio/mpeg", "audio/mp3"):
                raise ValidationError("Telnyx did not return MP3 audio for this voice.")
            return {"base64_audio": base64.b64encode(response.content).decode("ascii")}
        try:
            result = response.json()
            if allow_missing and result is None:
                raise ValidationError("Telnyx returned an empty result instead of a resource.")
            return result
        except ValueError as exc:
            raise ValidationError(
                "Telnyx API returned an invalid JSON response."
            ) from exc

    @api.model
    def _telnyx_get_recording_download_url(self, recording_id):
        """Return a fresh download link for a stored Telnyx recording.

        Telnyx keeps the recording, but every link it hands out (webhook
        ``RecordingUrl`` and ``download_urls``) is a signed S3 URL valid for
        10 minutes, so a link must be requested right before each download.
        Returns '' when the recording has no downloadable file.
        """
        response = self.sudo()._telnyx_api_request(
            'GET', 'recordings/{}'.format(recording_id))
        recording = response.get('data', response) if not has_errors(response) else None
        if not isinstance(recording, dict) or recording.get('id', recording_id) != recording_id:
            # An explicit mismatch must not trigger the legacy URL fallback.
            return ''
        urls = recording.get('download_urls')
        if has_errors(urls):
            return ''
        link = urls.get('mp3') or urls.get('wav')
        return link if isinstance(link, str) else ''

    def telnyx_sync(self):
        from .inventory import CONFIRMED_SYNC
        self._telnyx_require_admin()
        if not self.env.su and self.env.context.get('telnyx_confirmed_sync') is not CONFIRMED_SYNC:
            return self.action_telnyx_review_sync()
        self._sync_telnyx_account()

    def _sync_telnyx_account(self):
        warnings = []
        self._telnyx_check_binding()
        if not self.sudo().get_param("telnyx_api_key"):
            raise ValidationError("You must set the Telnyx API key!")
        api_url_check = self.check_api_url()
        if api_url_check:
            raise ValidationError(api_url_check)
        try:
            try:
                self._ensure_telnyx_account_sid()
            except Exception as e:
                # Click-to-call needs it, the rest of the sync does not.
                logger.warning('Cannot resolve the Telnyx account SID: %s', e)
            profile = self._ensure_telnyx_outbound_voice_profile()
            if self.env.context.get('telnyx_switch_account') and not profile:
                raise ValidationError("Unable to configure the outbound voice profile.")
            self._ensure_telnyx_messaging_profile()
            try:
                self._sync_telnyx_tts_voices()
            except Exception as e:
                warnings.append("Voice catalog")
                logger.warning(
                    "Cannot refresh the Telnyx TTS voice catalog: %s", e)
            # Checked after the numbers are known, at the end of the sync.
            self.env["connect.telnyx.texml"].sync()
            self.env["connect.telnyx.ai_assistant"].sync()
            self.env["connect.telnyx.domain"].sync()
            self.env["connect.telnyx.number"].sync()
            self.env["connect.telnyx.outgoing_callerid"].sync()
            # WhatsApp/RCS onboarding is optional on the Telnyx account —
            # keep their sync failures non-fatal (ADR-033).
            for model, title in [
                ("connect.telnyx.whatsapp_sender", "WhatsApp Senders"),
                ("connect.telnyx.whatsapp_template", "WhatsApp Templates"),
                ("connect.telnyx.rcs_agent", "RCS Agents"),
            ]:
                try:
                    # The next catalog can still sync after a local constraint
                    # failure. Never commit the first half of a failed import.
                    with self.env.cr.savepoint():
                        self.env[model].sync()
                except Exception as e:
                    warnings.append(title)
                    logger.warning('%s sync failed: %s', title, e)
                    self.connect_notify(
                        # The notification renders its message as trusted HTML.
                        "{} sync failed: {}".format(title, escape(format_connect_response(e))),
                        title="Sync Warning", warning=True, sticky=True)
            if not self._check_telnyx_outbound_destinations():
                warnings.append("Outbound destinations")
            if not self.env.context.get('telnyx_switch_account'):
                self.connect_notify(
                    "Telnyx account synced successfully", title="Sync Complete")
            return warnings
        except ValidationError:
            raise
        except Exception as e:
            status = getattr(e, 'status_code', None)
            text = str(e)
            # Error text can quote IDs and phone numbers with the same digits.
            if status == 401 or status is None and ('Authentication failed' in text or '401' in text):
                raise ValidationError(
                    'Error authenticating requests to the Telnyx API! '
                    'Check your API key!'
                )
            if (status == 403 or '10006' in text
                    or 'not authorized' in text.lower()):
                # Telnyx API keys are account-wide (no per-resource scopes),
                # so a 403 here is an account-level restriction — typically
                # the Voice / TeXML product is not enabled or the account is
                # not verified — not a key permission the user can toggle.
                raise ValidationError(
                    'Telnyx denied access to a required resource (HTTP 403). '
                    'Your Telnyx account is not authorized to use this '
                    'product — most often Voice / TeXML applications. Telnyx '
                    'API keys grant full account access and cannot be scoped '
                    'per resource, so this is an account-level restriction, '
                    'not an API key permission. Verify your account and '
                    'enable Voice in the Telnyx Mission Control portal '
                    '(https://portal.telnyx.com), then run Sync again.'
                )
            raise

    def _ensure_telnyx_account_sid(self):
        """Store the TeXML account SID, which the API reports as the
        organization id. It is required by every TeXML call and there is
        no reason to make the administrator copy it by hand."""
        account_sid = self.sudo().get_param('telnyx_account_sid')
        if account_sid:
            return account_sid
        account_sid = self._telnyx_identity()
        if account_sid:
            self.sudo().set_param('telnyx_account_sid', account_sid)
            debug(self, 'Telnyx account SID set to {}.'.format(account_sid))
        return account_sid

    def _ensure_telnyx_outbound_voice_profile(self):
        """Return the outbound voice profile every connection must carry.

        Telnyx refuses an outbound call from a connection that has no
        outbound voice profile — the INVITE is rejected before any
        webhook is sent, so a SIP hardphone registers fine and then
        cannot dial out at all.
        """
        profile_id = self.sudo().get_param('telnyx_outbound_voice_profile_id')
        if profile_id:
            return profile_id
        try:
            response = self._telnyx_api_request(
                'GET', 'outbound_voice_profiles', params={'page[size]': 20})
            for profile in response.get('data') or []:
                if profile.get('enabled', True):
                    profile_id = profile.get('id')
                    break
            if not profile_id:
                payload = {'name': 'Odoo Connect',
                           'traffic_type': 'conversational',
                           'service_plan': 'global'}
                regions = self._telnyx_local_regions()
                if regions:
                    payload['whitelisted_destinations'] = regions
                created = self._telnyx_api_request(
                    'POST', 'outbound_voice_profiles', payload=payload)
                profile_id = (created.get('data') or {}).get('id')
        except Exception as e:
            # Attaching the profile is what enables outbound calls, but a
            # resource is still worth creating without it.
            logger.warning(
                'Cannot resolve the Telnyx outbound voice profile: %s', e)
            return False
        if profile_id:
            self.sudo().set_param(
                'telnyx_outbound_voice_profile_id', profile_id)
            debug(self, 'Telnyx outbound voice profile: {}'.format(profile_id))
            self._read_telnyx_outbound_destinations(profile_id)
        return profile_id

    @staticmethod
    def _confirmed_voice_profile(response, profile_id):
        profile = response.get('data', response) if not has_errors(response) else None
        if not isinstance(profile, dict) or str(profile.get('id', profile_id)) != str(profile_id):
            return None
        allowed = profile.get('whitelisted_destinations', [])
        if not isinstance(allowed, list) or not all(isinstance(code, str) for code in allowed):
            return None
        return profile

    def _read_telnyx_outbound_destinations(self, profile_id=None):
        """Mirror the profile whitelist into the settings field."""
        profile_id = profile_id or self.sudo().get_param(
            'telnyx_outbound_voice_profile_id')
        if not profile_id:
            return False
        try:
            response = self._telnyx_api_request('GET', 'outbound_voice_profiles/{}'.format(profile_id))
            profile = self._confirmed_voice_profile(response, profile_id)
            if not profile or 'whitelisted_destinations' not in profile:
                return False
        except Exception as e:
            logger.warning('Cannot read the outbound voice profile: %s', e)
            return False
        destinations = ', '.join(profile.get('whitelisted_destinations') or [])
        self.sudo().with_context(skip_protected_fields=True).set_param(
            'telnyx_outbound_destinations', destinations)
        return destinations

    def _push_telnyx_outbound_destinations(self, destinations):
        """Save the destinations an administrator typed onto the profile."""
        profile_id = self.sudo().get_param('telnyx_outbound_voice_profile_id')
        if not profile_id:
            profile_id = self._ensure_telnyx_outbound_voice_profile()
        if not profile_id:
            raise ValidationError(
                'Synchronize the Telnyx account first: no outbound voice '
                'profile is known yet.')
        regions = [
            code.strip().upper()
            for code in (destinations or '').replace(';', ',').split(',')
            if code.strip()
        ]
        result = self._telnyx_api_request(
            'PATCH', 'outbound_voice_profiles/{}'.format(profile_id),
            payload={'whitelisted_destinations': regions})
        profile = self._confirmed_voice_profile(result, profile_id)
        # Some PATCH responses acknowledge only the ID or have no body.
        if profile is None or set(profile.get('whitelisted_destinations', regions)) != set(regions):
            raise ValidationError('Check the allowed destinations on the Telnyx voice profile.')
        # First-time discovery mirrors the old list while resolving the profile.
        self.sudo().with_context(skip_protected_fields=True).set_param(
            'telnyx_outbound_destinations', ', '.join(regions))
        debug(self, 'Telnyx outbound destinations set to {}'.format(
            regions or 'all'))
        return regions

    def _refresh_telnyx_ai_summary_insight(self, instructions):
        """Rebuild the summary insight after an administrator edited it.

        Telnyx owns the insight text, so the stored insight is dropped and
        recreated with the new instructions; the insight group survives and
        keeps the webhook Odoo listens on.  Old conversations keep the
        summaries they were generated with.
        """
        settings = self.sudo()
        insight_id = settings.get_param('telnyx_ai_summary_insight_id')
        if not insight_id:
            # Nothing is published yet: the next account sync creates the
            # insight straight from the stored instructions.
            return False
        if not settings.get_param('telnyx_api_key'):
            return False
        try:
            settings._telnyx_api_request(
                'DELETE', 'ai/conversations/insights/{}'.format(insight_id))
        except Exception as e:
            # An orphaned insight is harmless; refusing the save is not.
            logger.warning(
                'Cannot delete the Telnyx summary insight %s: %s',
                insight_id, e)
        settings.set_param('telnyx_ai_summary_insight_id', False)
        self.env['connect.telnyx.ai_assistant']._ensure_summary_group(
            instructions=instructions)
        debug(self, 'Telnyx AI summary insight recreated')
        return settings.get_param('telnyx_ai_summary_insight_id')

    @api.model
    def _telnyx_local_regions(self):
        """Country codes Odoo is expected to place calls to.

        Derived from the numbers the account owns and the company
        country, so a fresh outbound voice profile is not created with
        Telnyx's US/CA default on, say, a Polish account.
        """
        regions = set()
        callerids = self.env['connect.telnyx.outgoing_callerid'].sudo().search([])
        numbers = self.env['connect.telnyx.number'].sudo().search([])
        for number in callerids.mapped('number') + numbers.mapped('phone_number'):
            if not number:
                continue
            try:
                parsed = phonenumbers.parse(number, None)
                region = phonenumbers.region_code_for_number(parsed)
            except Exception:
                region = None
            # Non-geographic numbers such as +800 report 001, not a country.
            if region and region != phonenumbers.REGION_CODE_FOR_NON_GEO_ENTITY:
                regions.add(region)
        country = self.env.company.country_id.code
        if country:
            regions.add(country)
        return sorted(regions)

    def _check_telnyx_outbound_destinations(self):
        """Warn when the profile forbids the destinations we dial.

        Telnyx rejects an outbound call to a country missing from the
        profile's whitelist before any webhook is sent, which otherwise
        looks like a phone that simply cannot dial.
        """
        profile_id = self.sudo().get_param('telnyx_outbound_voice_profile_id')
        if not profile_id:
            return True
        try:
            response = self._telnyx_api_request('GET', 'outbound_voice_profiles/{}'.format(profile_id))
            profile = self._confirmed_voice_profile(response, profile_id)
        except Exception as e:
            logger.warning('Cannot read the outbound voice profile: %s', e)
            return True
        if not profile or 'whitelisted_destinations' not in profile:
            return True
        allowed = profile['whitelisted_destinations']
        self.sudo().with_context(skip_protected_fields=True).set_param(
            'telnyx_outbound_destinations', ', '.join(allowed))
        if not allowed:
            return True
        missing = [r for r in self._telnyx_local_regions() if r not in allowed]
        if not missing:
            return True
        message = (
            "The Telnyx outbound voice profile '{}' allows calls to {} only, "
            "so calls to {} are rejected by Telnyx. Add the missing "
            "destinations to the profile in Mission Control.".format(
                profile.get('name') or profile_id,
                ', '.join(allowed), ', '.join(missing)))
        logger.warning(message)
        self.connect_notify(
            str(escape(message)), title='Outbound Calls Blocked', warning=True, sticky=True)
        return False

    def _update_telnyx_messaging_webhook(self, profiles, profile_id, webhook_url):
        """Update only the webhook unless Telnyx requires the existing destinations."""
        try:
            profiles.update(profile_id, webhook_url=webhook_url)
            return
        except Exception as exc:
            body = getattr(exc, 'body', None)
            errors = body.get('errors') if isinstance(body, dict) else None
            if (getattr(exc, 'status_code', None) != 400 or not isinstance(errors, list)
                    or len(errors) != 1 or not isinstance(errors[0], dict)
                    or str(errors[0].get('code')) != '40331'):
                raise

        # Never infer SMS permissions from voice settings or a new profile's defaults.
        current = profiles.retrieve(profile_id).data
        if (getattr(current, 'id', None) != profile_id or getattr(current, 'ai_assistant_id', None)
                or self.env['connect.telnyx.ai.messaging'].sudo().search_count([('profile_sid', '=', profile_id)])):
            raise ValidationError('The messaging profile changed. Review the routes again.')
        if current.webhook_url == webhook_url:
            return
        destinations = getattr(current, 'whitelisted_destinations', None)
        if not isinstance(destinations, list) or not destinations or not all(
                isinstance(code, str) and re.fullmatch(r'[A-Z]{2}|\*', code) for code in destinations):
            raise ValidationError(
                'Set allowed destinations on the messaging profile in Telnyx, then review and sync again.')
        profiles.update(profile_id, webhook_url=webhook_url, whitelisted_destinations=destinations)

    def _ensure_telnyx_messaging_profile(self):
        """Get or create the messaging profile used for Odoo messaging."""
        self._telnyx_check_binding()
        client = self.get_telnyx_client()
        api_url = self.sudo().get_param('api_url')
        webhook_url = callback_url(api_url, 'telnyx/webhook/message')
        from .inventory import CONFIRMED_SYNC
        reviewed = self.env.context.get('telnyx_confirmed_sync') is CONFIRMED_SYNC
        profile_id = (self.env.context['telnyx_reviewed_profile'] if reviewed
                      else self.sudo().get_param('telnyx_messaging_profile_id'))
        dedicated = set(self.env['connect.telnyx.ai.messaging'].sudo().search([]).mapped('profile_sid'))
        current = {}
        if reviewed and profile_id:
            current = self._telnyx_inventory('messaging_profiles').get(profile_id)
            if not current or current.get('ai_assistant_id') or profile_id in dedicated:
                raise ValidationError('The messaging profile changed. Review the routes again.')
        if profile_id in dedicated:
            profile_id = False
        if profile_id:
            try:
                if current.get('webhook_url') != webhook_url:
                    self._update_telnyx_messaging_webhook(client.messaging_profiles, profile_id, webhook_url)
                if reviewed:
                    self.sudo().set_param('telnyx_messaging_profile_id', profile_id)
                return profile_id
            except Exception as e:
                status = getattr(e, 'status_code', None)
                # Without a status only the text is left. Otherwise it can quote an ID containing 404.
                if reviewed or status not in (None, 404) or (
                        status is None and 'not found' not in str(e).lower() and '404' not in str(e)):
                    raise
                debug(self, 'Messaging profile {} not found, recreating.'.format(
                    profile_id))
        # A reviewed plan either selected an exact ID or authorized creation.
        for profile in (() if reviewed else client.messaging_profiles.list()):
            if (profile.name == 'Odoo Connect' and profile.id not in dedicated
                    and not getattr(profile, 'ai_assistant_id', None)):
                if getattr(profile, 'webhook_url', None) != webhook_url:
                    self._update_telnyx_messaging_webhook(client.messaging_profiles, profile.id, webhook_url)
                self.sudo().set_param('telnyx_messaging_profile_id', profile.id)
                return profile.id
        profile = client.messaging_profiles.create(
            name='Odoo Connect',
            webhook_url=webhook_url,
            whitelisted_destinations=['*'])
        self.sudo().set_param('telnyx_messaging_profile_id', profile.data.id)
        return profile.data.id

    def compute_telnyx_sip_uri(self, user):
        return "sip:{}".format(user.connect_user.telnyx_uri)

    @api.private
    def get_telnyx_external_call_route(self, number, callerId, status_url):
        call_duration_limit = int(self.sudo().get_param('call_duration_limit'))
        texml = """
        <Response>
            <Dial callerId="{}" timeLimit="{}"><Number statusCallback='{}' statusCallbackEvent='initiated answered completed'>{}</Number></Dial>
        </Response>
        """.format(
            callerId, call_duration_limit, status_url, number
        )
        return texml

    @api.model
    def telnyx_originate_selected(self, number, res_model=None, res_id=None, *, telnyx_method, telnyx_phone_field=None):
        # A provider-specific selection must never fall through to another adapter.
        if self._get_originate_provider() != 'telnyx':
            raise ValidationError('Your calling provider changed. Choose the phone again.')
        options = {'telnyx_method': telnyx_method}
        if res_model == 'hr.employee' and telnyx_phone_field:
            options['telnyx_phone_field'] = telnyx_phone_field
        return self._originate_telnyx(number, res_model, res_id, self.env.user, options)

    @api.model
    def originate_call(self, number, res_model=None, res_id=None, user=None, **kwargs):
        # Dispatch by the user's click-to-call provider; fall through to
        # other installed telephony modules when it is not Telnyx.
        if self._get_originate_provider(user) != 'telnyx':
            return super().originate_call(
                number, res_model=res_model, res_id=res_id, user=user, **kwargs)
        user = user or self.env.user
        result = self._originate_telnyx(number, res_model, res_id, user, kwargs)
        if res_model and res_id:
            # The shared dispatcher also cached the raw number. Our channel
            # now owns this source, so a later call must not inherit it.
            user.sudo().connect_user[:1]._pop_originate_origin(number)
        return result

    def _originate_telnyx(self, number, res_model, res_id, user, kwargs, voice=None):
        # The private wizard supplies the transport. Never accept it from RPC kwargs.
        if not (self.env.su or self.env.user.has_group('connect.group_admin')
                or (user == self.env.user and self.env.user.has_group('connect.group_user'))):
            raise AccessError('You can only call from your own Connect phone.')
        connect_user = user.connect_user
        if not connect_user:
            raise ValidationError("User does not have a PBX user defined!")
        methods = connect_user._telnyx_call_methods()
        method = kwargs.get('telnyx_method', next(iter(methods), None))
        if not isinstance(method, str) or method not in methods:
            raise ValidationError("This Telnyx phone is unavailable. Choose an active phone.")
        if not isinstance(number, str) or not re.fullmatch(r'[+0-9(). *#-]{1,48}', number):
            raise ValidationError('Enter an extension or a phone number.')
        digits = re.sub(r'[(). -]', '', number)
        exten = self.env['connect.user']._dial_extension(digits)
        if voice and (exten or method != 'client' or user != self.env.user or voice.phone != number):
            raise ValidationError('Use the confirmed WhatsApp contact and web phone.')
        if exten:
            exten._check_inline_dial()
            number = digits
        else:
            number = strip_number(digits)
            if not re.fullmatch(r'(?:\+|00)?[0-9]+', digits) or not re.fullmatch(r'[1-9][0-9]{0,14}', number):
                raise ValidationError('Enter an extension or a phone number.')
            if len(number) > MAX_EXTEN_LEN:
                number = '+' + number
        obj = self.env[res_model].browse(res_id).exists() if res_model and res_id else False
        company = self.env['res.company'].browse(methods[method][2])
        if res_model and res_id:
            if not obj:
                raise ValidationError('The source record no longer exists.')
            obj.ensure_one()
            obj.check_access('read')
            if ('company_id' in obj._fields and obj._fields['company_id'].type == 'many2one'
                    and obj._fields['company_id'].comodel_name == 'res.company' and obj.company_id):
                if company and company != obj.company_id:
                    raise ValidationError('Choose a phone that belongs to the company of this document.')
                company = obj.company_id
        if (res_model and not exten and not voice and not digits.startswith(('+', '00'))
                and len(digits) > MAX_EXTEN_LEN):
            if not obj:
                raise ValidationError('Save the source record before dialing a local phone number.')
            country = connect_user._telnyx_document_country(obj, digits, kwargs.get('telnyx_phone_field'))
            number = obj._phone_format(number=digits, country=country)
            if not number:
                raise ValidationError('Check the phone number and country before calling.')
        if voice:
            company = self.env.company
        if company and (company not in self.env.companies or company not in user.sudo().company_ids):
            raise AccessError('Select a phone and document in an active company of the employee.')
        account_sid = self._ensure_telnyx_account_sid()
        if not account_sid:
            raise ValidationError(
                "Set the Telnyx Account SID in Telnyx settings first!")
        client = self.get_telnyx_client()
        partner_id = False
        caller_name = ""
        if res_model == "res.partner" and obj:
            partner_id = res_id
            caller_name = obj.display_name
        elif obj and hasattr(obj, "partner_id") and obj.partner_id:
            partner_id = obj.partner_id.id
            caller_name = obj.partner_id.display_name
        elif obj and hasattr(obj, "partner") and obj.partner:
            partner_id = obj.partner.id
            caller_name = obj.partner.display_name
        if partner_id:
            contact = self.env['res.partner'].with_user(user).with_context(
                allowed_company_ids=[(company or user.company_id).id]).browse(partner_id)
            if not contact.has_access('read') or (company and contact.company_id and contact.company_id != company):
                partner_id = False
                caller_name = ''
        if method != 'client':
            to = connect_user._telnyx_credential_uri(methods[method][1])
        else:
            # X- URI parameters surface as custom headers in the TelnyxRTC
            # notification, mirroring Twilio's client: URL parameters.
            # Telnyx rejects a header with an empty value ("The
            # 'custom_headers' parameter is invalid"), so only the
            # parameters that carry a value are sent.
            to = connect_user._telnyx_credential_uri(
                connect_user.telnyx_client_username,
                [
                    ('X-autoAnswer', 'yes'),
                    ('X-Partner', partner_id or ''),
                    ('X-CallerName', caller_name or ''),
                    ('X-From', number),
                ])
        api_url = self.sudo().get_param("api_url")
        status_url = callback_url(api_url, "telnyx/webhook/callstatus")
        if voice:
            callerId = voice.whatsapp_sender_id.number
            texml = voice._voice_xml(status_url, int(self.sudo().get_param('call_duration_limit')))
        elif exten:
            callerId = connect_user.telnyx_exten.number
            if not callerId:
                raise ValidationError('Set your extension before placing an internal call.')
            texml = self.env['connect.call']._telnyx_inline_route(exten, company, callerId)
        else:
            default_number = self.env[
                "connect.telnyx.outgoing_callerid"
            ].search([("is_default", "=", True)], limit=1)
            if connect_user.telnyx_outgoing_callerid:
                callerId = connect_user.telnyx_outgoing_callerid.number
            else:
                callerId = default_number.number
            if not callerId or (connect_user.telnyx_outgoing_callerid and not connect_user.telnyx_outgoing_callerid.active):
                raise ValidationError('Choose an active outgoing caller ID before calling.')
            texml = self.get_telnyx_external_call_route(
                number, callerId, status_url
            )
        # A generated Dial already records the bridge in mandatory mode.
        # Avoid creating a second copy on the browser callback as well.
        policy = self.sudo().get_param('telnyx_recording_policy') or 'legacy'
        record = self._telnyx_auto_record(connect_user.record_calls)
        if exten and (policy == 'mandatory' or 'record="record-from-' in str(texml)):
            record = False
        record_status_url = callback_url(api_url, "telnyx/webhook/recordingstatus")
        texml_url = callback_url(api_url, "telnyx/webhook/callaction")
        debug(self, 'Originate destination TeXML: {}'.format(texml))
        # Telnyx rejects a TeXML originate without ApplicationSid, even
        # when the dialplan is supplied inline.
        # The authorized caller can recover this one system resource.
        # Drop RPC defaults before creating a privileged TeXML record.
        numbers = self.env['connect.telnyx.number'].with_context({}, skip_telnyx_sync=True).sudo()
        application = numbers.get_number_app(create_if_missing=not voice)
        if not application.sid:
            if voice:
                raise ValidationError('Set up the Telnyx number application before placing WhatsApp calls.')
            application.update_telnyx_app(client)
        # Posted directly rather than via client.texml.accounts.calls.calls():
        # that SDK method has changed shape across telnyx releases (flat
        # kwargs, params=, body=) and the body= variant sends the keys
        # without their API aliases. The TeXML API takes PascalCase names.
        payload = {
            'ApplicationSid': application.sid,
            'Url': texml_url,
            'UrlMethod': 'POST',
            'Texml': str(texml),
            'To': to,
            'From': callerId,
            'StatusCallback': status_url,
            'StatusCallbackEvent': 'initiated answered completed',
        }
        redaction = self._redaction()
        if record:
            if redaction:
                payload['RecordingRedaction'] = redaction
            payload.update({
                'Record': True,
                'RecordingChannels': 'dual',
                'RecordingStatusCallback': record_status_url,
                'RecordingStatusCallbackEvent': 'in-progress completed absent',
            })
        channel_sid = self._telnyx_submit_call(account_sid, payload, user.id, company.id, voice)
        if not channel_sid:
            return False
        activity = kwargs.get('telnyx_activity')
        agenda = False
        if (isinstance(activity, models.BaseModel) and activity._name == 'mail.activity'
                and activity.user_id == user and activity.res_model == res_model and activity.res_id == res_id):
            agenda = {'activity': activity.id, 'user': user.id, 'model': res_model,
                      'id': res_id, 'partner': partner_id}
        elif obj and not voice and hasattr(obj, 'message_post'):
            # Pin the document to the provider SID, including when a selected
            # device bypasses the shared click-to-call dispatcher.
            agenda = {'activity': False, 'user': user.id, 'model': obj._name, 'id': obj.id}
        self.env["connect.channel"].with_context({}).sudo()._telnyx_bind_originate(
            to, {
                "sid": channel_sid,
                "technical_direction": "outbound-api",
                "telnyx_origin_company_id": company.id,
                "telnyx_wa_kind": 'outbound' if voice else False,
                "call_type": 'whatsapp' if voice else 'phone',
                "telnyx_agenda_source": agenda,
                "telnyx_capture_policy": policy,
                "telnyx_redaction_scope": redaction,
                "telnyx_browser_callback": method == 'client',
                "caller_user": user.id,
                "caller_pbx_user": connect_user.id,
                "partner": partner_id,
                "called": number,
                "caller": callerId,
            }
        )
        if voice:
            return True

    def _telnyx_call_once(self, request, submit):
        # Odoo retries the RPC on the same cursor with new transaction
        # callbacks. Preserve only the immutable acceptance for each request
        # position. A changed route must never start another paid call.
        cr = self.env.cr
        position = cr.postrollback.data.get('telnyx_call', 0)
        cr.postrollback.data['telnyx_call'] = position + 1
        # ORM reset clears cr.cache. Keep receipts in rollback callbacks
        # instead. A rollback re-arms the hook even if the next attempt
        # fails before reaching this method. Commit drops both queues.
        key = 'connect_telnyx.accepted_calls'
        accepted = cr.prerollback.data.get(key)
        if accepted is None:
            accepted = {}

            def restore():
                cr.prerollback.data[key] = accepted
                cr.prerollback.add(lambda: cr.postrollback.add(restore))

            restore()
        intent = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).digest()
        if position in accepted:
            previous, sid = accepted[position]
            if previous != intent:
                raise ValidationError('The call changed during a retry. Check Telnyx before dialing again.')
            return sid
        sid = submit()
        if sid:
            accepted[position] = (intent, sid)
        return sid

    def _telnyx_submit_call(self, account, payload, user_id, company_id, voice):
        return self._telnyx_call_once(
            [account, payload, user_id, company_id, bool(voice)],
            lambda: self._telnyx_send_call(account, payload, voice))

    def _telnyx_send_call(self, account, payload, voice):
        options = {'idempotency_key': voice.sudo().voice_review} if voice else {}
        try:
            response = self._telnyx_api_request(
                'POST', 'texml/Accounts/{}/Calls'.format(account), payload=payload, **options) or {}
            if has_errors(response):
                if voice:
                    return False
                raise ValidationError('Call unconfirmed. Check the Telnyx call log before retrying.')
            sid = response.get('sid') or (response.get('data') or {}).get('sid')
        except (UserError, requests.RequestException, AttributeError, ValueError):
            if voice:
                return False
            raise
        if voice and (not isinstance(sid, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', sid)):
            return False
        if not isinstance(sid, str) or not re.fullmatch(r'[A-Za-z0-9._+/:=-]{1,256}', sid):
            raise ValidationError('Call unconfirmed. Check the Telnyx call log before retrying.')
        return sid

    @api.model
    def telnyx_check_call_failure(self, cause=None, sip_code=None):
        """Confirm whether a failed web-phone call was caused by an
        exhausted Telnyx balance (ADR-040).

        Telnyx rejects every origination on a billing-blocked account with
        404 UNALLOCATED_NUMBER ("Not found D19"), which is indistinguishable
        from a wrong number on the client. The web phone calls this method
        for such failures; it verifies the balance against the API and
        returns a trustworthy message. Only members of the Connect groups
        get an answer, and only admins see the actual amount.
        """
        has_admin_group = self.env.user.has_group('connect.group_admin')
        if not (has_admin_group or self.env.user.has_group('connect.group_user')):
            return {'balance_blocked': False}
        try:
            client = self.sudo().get_telnyx_client()
            data = client.balance.retrieve().data
            from .number_catalog import money
            value = money(getattr(data, 'available_credit', None), signed=True)
            if value is False or float(value) > 0:
                return {'balance_blocked': False}
            debug(self, 'A call failure coincides with exhausted account credit.')
            if has_admin_group:
                message = (
                    'The Telnyx account balance is exhausted (available '
                    'credit: {} {}). Calls are blocked until the account '
                    'is topped up.'.format(
                        value,
                        getattr(data, 'currency', 'USD')))
            else:
                message = (
                    'The telephony provider account is out of balance and '
                    'calls are blocked. Please contact your administrator.')
            return {'balance_blocked': True, 'message': message}
        except Exception as e:
            debug(self, 'telnyx_check_call_failure: {}'.format(type(e).__name__),
                  level='error')
            return {'balance_blocked': False}

    def get_telnyx_balance(self):
        """Refresh only account credit. No subscriber data in notifications."""
        self._telnyx_require_admin()
        self._telnyx_check_binding()
        try:
            values, _available = self._telnyx_credit_values()
        except (UserError, KeyError, TypeError, ValueError):
            raise ValidationError('Cannot read the Telnyx balance. Check account access.') from None
        self.search([], limit=1).write(values)
        return values['telnyx_balance']

    def write(self, vals):
        if self.env.context.get("skip_protected_fields"):
            return super(Settings, self).write(vals)
        res = super(Settings, self).write(vals)
        if 'telnyx_outbound_destinations' in vals:
            # Owned by the outbound voice profile in Telnyx, not by Odoo.
            self._push_telnyx_outbound_destinations(
                vals['telnyx_outbound_destinations'])
        if 'telnyx_ai_summary_instructions' in vals:
            # get_param is cached and the registry cache is only cleared at
            # the end of this write, so pass the new text explicitly.
            self._refresh_telnyx_ai_summary_insight(
                vals['telnyx_ai_summary_instructions'])
        changed_fields = {}
        for field_name in TELNYX_PROTECTED_FIELDS:
            if field_name in vals:
                secret = (vals[field_name] or "").strip()
                if secret and not secret.strip("*"):
                    continue
                changed_fields[field_name.replace("display_", "")] = secret or False
                changed_fields[field_name] = "*" * len(secret) or False
        if changed_fields:
            self.with_context(
                skip_protected_fields=True
            ).sudo().write(changed_fields)
        if release.version_info[0] >= 17:
            self.env.registry.clear_cache()
        else:
            self.clear_caches()
        return res
