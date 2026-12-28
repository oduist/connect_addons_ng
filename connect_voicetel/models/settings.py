# -*- coding: utf-8 -*-
import functools
import logging
import re
from urllib.parse import urljoin, urlparse

from odoo import fields, models, api
from odoo.exceptions import AccessError, ValidationError
from voiceml import Client
from voiceml.exceptions import ApiError, AuthenticationError
from voiceml.models import CreateCallRequest

from odoo.addons.connect.models.settings import PROTECTED_FIELDS, debug
from odoo.addons.connect.system_parameters import get_system_param

from .voiceml_response import Dial, VoiceResponse


logger = logging.getLogger(__name__)

MAX_EXTEN_LEN = 4

# The core settings store submitted secrets, mask the display field and remove
# a secret whose display field was emptied.
if "display_voicetel_api_key" not in PROTECTED_FIELDS:
    PROTECTED_FIELDS.append("display_voicetel_api_key")

# Default API host for the VoiceML SDK.
DEFAULT_VOICETEL_API_HOST = 'voiceml.voicetel.com'
# Tenant SIP domains live under this suffix: the registrar only
# authenticates *.vml.voice.tel names (ADR-129 decision 9).
DEFAULT_VOICETEL_SIP_SUFFIX = 'vml.voice.tel'
DEFAULT_VOICETEL_STUN_SERVER = 'stun:stun.l.google.com:19302'
# The SIP over WebSocket listener is tied to the SIP domain:
# wss://<domain_name>:8443 (VoiceML Phone uses the same address).
VOICETEL_WSS_PORT = 8443
# Advisory lock namespace shared with the webhook controller.
WEBHOOK_LOCK = 'connect_voicetel.webhook'
# Marks the dialplan shown on the extension form. A plain object, because no
# context sent over RPC can contain it.
DIALPLAN_PREVIEW = object()


def system_only(method):
    """Refuse a user who calls the method over RPC.

    Odoo 15 has no api.private. The names stay public because VoiceML apps
    store them, so allow only sudo() code and the webhook user, which runs the
    controllers without sudo().
    """
    @functools.wraps(method)
    def checked(self, *args, **kwargs):
        env = self.env
        if not (env.su or env.user == env.ref('connect.user_connect_webhook')
                or env.context.get('voicetel_preview') is DIALPLAN_PREVIEW):
            raise AccessError('Only VoiceTel webhooks can call this method.')
        return method(self, *args, **kwargs)
    return checked


def format_connect_response(text):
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

    voicetel_account_sid = fields.Char(string="Account SID")
    # Never grant this to connect.group_webhook: the webhook user is the
    # identity of all public webhook controllers, and get_param() returns
    # groups-restricted fields to group members. Signature validation in
    # the controllers reads the key via sudo() and is not affected.
    voicetel_api_key = fields.Char(groups="base.group_erp_manager")
    display_voicetel_api_key = fields.Char()
    voicetel_api_host = fields.Char(
        string='API Host', default=DEFAULT_VOICETEL_API_HOST, required=True,
        help='Hostname of the VoiceML REST API, without scheme or path.')
    voicetel_sip_suffix = fields.Char(
        string='SIP Domain Suffix', default=DEFAULT_VOICETEL_SIP_SUFFIX,
        required=True,
        help='Tenant SIP domains are created as <label>.<suffix>. The VoiceML '
             'registrar authenticates registrations and calls under this '
             'suffix only.')
    voicetel_stun_server = fields.Char(
        string='STUN Server', default=DEFAULT_VOICETEL_STUN_SERVER,
        help='STUN server for the browser phone. The WSS edge forces ICE, so '
             'a symmetric NAT without STUN leaves callers with one-way audio.')
    voicetel_phone_enabled = fields.Boolean(
        string='Browser Phone', default=True,
        help='Load the VoiceTel web phone for users whose browser phone is '
             'enabled.')
    voicetel_balance = fields.Char(readonly=True)
    voicetel_auto_sync = fields.Boolean(default=True)
    voicetel_verify_requests = fields.Boolean(
        default=True, string="Verify VoiceTel Requests"
    )
    voicetel_fetch_call_prices = fields.Boolean(
        default=False,
        string="Fetch Call Prices",
        help="Fetch call prices from the VoiceML API after call completion."
    )

    @api.model
    def _voicetel_api_url(self):
        """Public URL callbacks are built on.

        The connect `api_url` parameter wins; when it is unset (a fresh
        install, the test rig) fall back to the instance's web.base.url. The
        computed connect.settings fields of the same name must not be read
        through get_param(), which would return a recordset.
        """
        # connect.api_url is the public URL set by the admin; when unset it
        # is seeded to web.base.url by set_defaults. Read the parameter
        # directly: the settings record is transient and tests set the same
        # parameter through it.
        url = get_system_param(self.env, 'connect.api_url')
        if url:
            return url
        return get_system_param(self.env, 'web.base.url') or ''

    @api.model
    def _voicetel_api_host(self):
        host = (self.sudo().get_param('voicetel_api_host') or '').strip()
        return (host or DEFAULT_VOICETEL_API_HOST).lower().rstrip('/')

    @api.model
    def get_media_auth(self, media_url):
        """VoiceML API credentials, and only for the VoiceML host.

        Recording media is served by the API with HTTP Basic auth. The host
        check is not cosmetic: once a tenant's own bucket took the recording
        the API answers with a redirect to a presigned S3 URL, and the API
        key must not be sent there.

        Odoo 15 has no api.private, so a public method is reachable over RPC:
        only system code running with sudo() may read the key.
        """
        if not self.env.su:
            return None
        parts = urlparse(media_url or '')
        # Basic auth over plain HTTP would expose the API key.
        if (parts.scheme != 'https'
                or (parts.hostname or '').lower() != self._voicetel_api_host()):
            return super().get_media_auth(media_url)
        settings = self.sudo()
        account_sid = settings.get_param('voicetel_account_sid')
        api_key = settings.get_param('voicetel_api_key')
        if not (account_sid and api_key):
            return super().get_media_auth(media_url)
        return (account_sid, api_key)

    @api.model
    def get_voicetel_client(self):
        """VoiceML SDK client for the configured account (ADR-129 as amended).

        The ``voiceml`` package is VoiceTel's own SDK: the same
        Twilio-compatible REST surface with native ``base_url`` host config
        and typed errors (``voiceml.exceptions.ApiError`` subclasses carrying
        ``code``), so no string matching on exception text.
        """
        try:
            # connect.settings is admin-only; credentials are read with sudo()
            # below, so no caller-level model access check is needed here.
            account_sid = self.sudo().get_param("voicetel_account_sid")
            api_key = self.sudo().get_param("voicetel_api_key")
            return Client(
                account_sid=account_sid,
                api_key=api_key,
                base_url='https://{}'.format(self._voicetel_api_host()),
            )
        except Exception as e:
            if "required" in str(e):
                raise ValidationError("Set the VoiceTel Account SID and API key first!")
            else:
                raise

    def voicetel_sync(self):
        if not (
            self.sudo().get_param("voicetel_account_sid")
            and self.sudo().get_param("voicetel_api_key")
        ):
            raise ValidationError("You must set the Account SID and API key!")
        api_url_check = self.check_api_url()
        if api_url_check:
            raise ValidationError(api_url_check)
        try:
            self.env["connect.voicetel.voiceml"].sync()
            self.env["connect.voicetel.domain"].sync()
            self.env["connect.voicetel.number"].sync()
            self.env["connect.voicetel.outgoing_callerid"].sync()
            self.connect_notify("VoiceTel account synced successfully", title="Sync Complete")
        except AuthenticationError:
            raise ValidationError(
                'Error authenticating requests to the VoiceML API! Check your API key!'
            )
        except ApiError as e:
            raise ValidationError(
                'VoiceTel sync failed: {}'.format(format_connect_response(e)))

    @api.model
    def voicetel_get_phone_settings(self):
        """Web phone configuration for the JsSIP client.

        The payload keys mirror what the phone component consumes in
        ``initUserAgent``; the per-user half (SIP credential, domain) comes
        from ``res.users.get_voicetel_sip_user_config``.
        """
        get_param = self.sudo().get_param
        return {
            "phone_enabled": bool(get_param("voicetel_phone_enabled")),
            "user_agent": {
                "phone_sip_protocol": "wss",
                "phone_stun_server": get_param("voicetel_stun_server") or "",
            },
        }

    @api.model
    def _voicetel_hold_webhooks(self, sid):
        """Make the webhooks of a new call wait for our commit.

        They can arrive before the record exists for them. A webhook that is
        already running keeps the lock: do not wait for it here.
        """
        self.env.cr.execute(
            'SELECT pg_try_advisory_xact_lock(hashtext(%s), hashtext(%s))',
            (WEBHOOK_LOCK, str(sid)))

    def voicetel_webhook_url(self, path):
        """Absolute Odoo URL for a VoiceML callback.

        VoiceML signs the URL as transmitted and has no edge concept, so no
        fragment is ever appended here (unlike the Twilio module's #e=edge).
        """
        api_url = self.sudo()._voicetel_api_url()
        return urljoin(api_url, path)

    def compute_voicetel_sip_uri(self, user):
        return "sip:{}".format(user.connect_user.voicetel_uri)

    def voicetel_external_call_route(self, number, callerId, status_url):
        call_duration_limit = int(self.sudo().get_param('call_duration_limit'))
        response = VoiceResponse()
        dial = Dial(callerId=callerId, timeLimit=call_duration_limit)
        dial.number(
            number,
            statusCallback=status_url,
            statusCallbackEvent='initiated answered completed',
        )
        response.append(dial)
        return response.to_xml()

    @api.model
    def originate_call(self, number, res_model=None, res_id=None, user=None, **kwargs):
        # Dispatch by the user's click-to-call provider; fall through to
        # other installed telephony modules when it is not VoiceTel.
        if self._get_originate_provider(user) != 'voicetel':
            return super().originate_call(
                number, res_model=res_model, res_id=res_id, user=user, **kwargs)
        # Extension 0100 is not extension 100, and extensions can be longer
        # than MAX_EXTEN_LEN.
        dialed = number.strip() if isinstance(number, str) else ""
        # As on the web phone: the trunk zero of "+44 (0)20" is not dialed after
        # a country code, except in Italy and San Marino.
        dialed = re.sub(r"^(\+(?!39|378)[\d\s.-]+)\(0\)", r"\1", dialed)
        dialed = re.sub(r"[\s()./-]", "", dialed)
        if not (dialed.isdecimal() and self.env["connect.voicetel.exten"].search_count(
                [("number", "=", dialed)])):
            dialed = strip_number(dialed)
            if not dialed:
                raise ValidationError("Enter a phone number to call!")
            if len(dialed) > MAX_EXTEN_LEN:
                dialed = "+{}".format(dialed)
        number = dialed
        client = self.get_voicetel_client()
        partner_id = False
        obj = self.env[res_model].browse(res_id) if res_model and res_id else False
        if res_model == "res.partner" and obj:
            partner_id = res_id
        elif obj and hasattr(obj, "partner_id") and obj.partner_id:
            partner_id = obj.partner_id.id
        elif obj and hasattr(obj, "partner") and obj.partner:
            partner_id = obj.partner.id
        if not user:
            user = self.env.user
        pbx_user = user.connect_user
        if not pbx_user:
            raise ValidationError("User does not have a PBX account defined!")
        if not (pbx_user.voicetel_sip_enabled and pbx_user.voicetel_username
                and pbx_user.voicetel_domain):
            raise ValidationError(
                "Enable the VoiceTel SIP phone for user {} first!".format(
                    pbx_user.name))
        # The agent leg is the user's SIP address on the tenant domain: the
        # registrar rings every device registered with that credential, the
        # browser phone included (ADR-129 decision 4).
        to = self.compute_voicetel_sip_uri(user)
        exten = self.env["connect.voicetel.exten"].search(
            [("number", "=", number)], limit=1
        )
        status_url = self.voicetel_webhook_url("voicetel/webhook/callstatus")
        if exten:
            # An extension-less caller must still present an identity: an
            # empty caller ID makes the platform substitute a number of its own.
            callerId = pbx_user.voicetel_caller_id()
            # Rendering the destination dialplan is system work: it reads the
            # callee's connect.user, which the record rules keep private to
            # its owner. Without sudo, calling a colleague's extension fails
            # with an AccessError on connect.user.
            # A call flow answers with a response object, not with text.
            voiceml = str(exten.sudo().render(
                request={'Caller': callerId, 'Called': number,
                         'Direction': 'outbound-api'}))
        else:
            callerId = pbx_user._voicetel_outgoing_number()
            if not callerId:
                raise ValidationError(
                    "Select a default outgoing caller ID first!")
            voiceml = self.voicetel_external_call_route(
                number, callerId, status_url
            )
        record = pbx_user.record_calls
        record_status_url = self.voicetel_webhook_url(
            "voicetel/webhook/recordingstatus")
        debug(self, 'Originate destination VoiceML: {}'.format(voiceml))
        try:
            channel = client.calls.create(CreateCallRequest(
                To=to,
                From=callerId,
                Twiml=voiceml,
                StatusCallback=status_url,
                Record=record,
                RecordingChannels="dual",
                RecordingStatusCallback=record_status_url,
                RecordingStatusCallbackEvent=["completed"],
                # VoiceML can send "initiated" before this transaction commits,
                # creating a second channel. Seed that state from the REST result.
                StatusCallbackEvent=["answered", "completed"],
            ))
        except ApiError as e:
            raise ValidationError('VoiceTel did not confirm the call: {}'.format(
                format_connect_response(e))) from e
        self._voicetel_hold_webhooks(channel.sid)
        leg = self.env["connect.channel"].sudo().create(
            {
                "sid": channel.sid,
                "status": "initiated",
                "to": to,
                "technical_direction": "outbound-api",
                "call_type": 'phone',
                "caller_user": user.id,
                "caller_pbx_user": pbx_user.id,
                "partner": partner_id,
                "called": number,
                "caller": callerId,
            }
        )
        self.env['connect.call'].sudo().process_call_event(leg)

    def get_voicetel_balance(self):
        """Fetch the current VoiceML account balance."""
        try:
            client = self.get_voicetel_client()
            try:
                balance_item = client.balance.fetch()
                balance = "{} {}".format(
                    balance_item.balance or '0.00', balance_item.currency or 'USD')
            except Exception as balance_error:
                if (
                    isinstance(balance_error, ApiError)
                    and balance_error.status_code == 404
                ):
                    balance = "Balance API not available for this account"
                    self.set_param('voicetel_balance', balance)
                    self.connect_notify(
                        "VoiceTel Balance: {}.".format(balance),
                        title="Balance Info",
                    )
                    return balance
                else:
                    raise balance_error
            self.set_param('voicetel_balance', balance)
            self.connect_notify(
                "VoiceTel Balance: {}".format(balance), title="Balance Update"
            )
            return balance
        except Exception as e:
            error_msg = "Failed to fetch VoiceTel balance: {}".format(str(e))
            self.connect_notify(error_msg, title="Balance Error", warning=True)
            raise ValidationError(error_msg)
