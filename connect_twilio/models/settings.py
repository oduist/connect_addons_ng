# -*- coding: utf-8 -*-
import logging
import re
from urllib.parse import urljoin, urlparse

from odoo import fields, models, api, release
from odoo.exceptions import ValidationError
from twilio.rest import Client
from twilio.twiml.voice_response import VoiceResponse
from twilio.http.http_client import TwilioHttpClient

from odoo.addons.connect.models.settings import debug
from odoo.addons.connect.models.shared_defaults import install_column_defaults
from .whatsapp import dial_whatsapp


logger = logging.getLogger(__name__)

TWILIO_LOG_LEVEL = logging.WARNING

MAX_EXTEN_LEN = 4

TWILIO_PROTECTED_FIELDS = [
    "display_auth_token",
    "display_twilio_api_secret",
]

TWILIO_EDGES = [
    ('ashburn', 'US East Coast (Virginia)'),
    ('umatilla', 'US West Coast (Oregon)'),
    ('dublin', 'Ireland'),
    ('frankfurt', 'Frankfurt'),
    ('sydney', 'Australia'),
    ('sao-paulo', 'Brazil'),
    ('tokyo', 'Japan'),
    ('singapore', 'Singapore'),
]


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

    def init(self):
        super().init()
        install_column_defaults(self, ('twilio_region', 'twilio_edge', 'aws_region'))

    account_sid = fields.Char(string="Account SID")
    # Never grant this to connect.group_webhook: the webhook user is the
    # identity of all public webhook controllers, and get_param() returns
    # groups-restricted fields to group members. Signature validation in
    # the controllers reads the token via sudo() and is not affected.
    auth_token = fields.Char(groups="base.group_erp_manager")
    display_auth_token = fields.Char()
    twilio_api_key = fields.Char()
    twilio_api_secret = fields.Char(groups="base.group_erp_manager")
    display_twilio_api_secret = fields.Char()
    twilio_balance = fields.Char(readonly=True)
    twilio_region = fields.Selection([
        ('us1', 'US East (Virginia)'),
        ('ie1', 'Ireland (Dublin)'),
        ('au1', 'Australia (Sydney)'),
    ], default='us1', required=True)
    twilio_edge = fields.Selection(
        selection=TWILIO_EDGES, required=True, default='ashburn'
    )
    twilio_auto_sync = fields.Boolean(default=True)
    twilio_verify_requests = fields.Boolean(
        default=True, string="Verify Twilio Requests"
    )
    twilio_browser_whatsapp = fields.Boolean('WhatsApp calls from the dial pad',
        help='Allow registered Twilio browser clients to call customers with active WhatsApp calling permission.')
    twilio_amd = fields.Selection([
        ('off', 'Off'), ('Enable', 'Identify who answered'),
        ('DetectMessageEnd', 'Detect the end of the greeting'),
    ], string='Answering machine detection', default='off',
        help='Optional billed detection on outbound customer phone calls.')
    twilio_amd_timeout = fields.Integer('Detection timeout (seconds)', default=30)
    twilio_reconcile_calls = fields.Boolean(
        'Reconcile calls automatically',
        help='Check a bounded batch of recent, unfinished calls against Twilio every five minutes.')
    twilio_recover_sid = fields.Char('Call SID to recover', copy=False, groups='connect.group_admin')
    fetch_call_prices = fields.Boolean(
        default=False,
        string="Fetch Call Prices",
        help="Enable fetching call prices from Twilio API after call completion."
    )

    @api.model
    def get_media_auth(self, media_url):
        """Twilio API credentials, and only for Twilio's own hosts.

        Recording media needs HTTP Basic auth whenever the account requires
        it. The host check is not cosmetic: an account with External Storage
        hands out a bucket URL of its own, and the Twilio auth token must not
        be sent there (that media needs the bucket's credentials, which
        Connect does not hold -- the player will report a 0-second recording
        and the proxy logs the upstream status).
        """
        if not self.env.su:
            return None
        parsed = urlparse(media_url or '')
        if parsed.scheme != 'https':
            return None
        host = (parsed.hostname or '').lower()
        if host != 'twilio.com' and not host.endswith('.twilio.com'):
            return super().get_media_auth(media_url)
        settings = self.sudo()
        account_sid = settings.get_param('account_sid')
        auth_token = settings.get_param('auth_token')
        if not (account_sid and auth_token):
            return super().get_media_auth(media_url)
        return (account_sid, auth_token)

    @api.model
    def get_client(self):
        try:
            # connect.settings is admin-only; credentials are read with sudo()
            # below, so no caller-level model access check is needed here.
            account_sid = self.sudo().get_param("account_sid")
            auth_token = self.sudo().get_param("auth_token")
            key = self.sudo().get_param("twilio_api_key")
            secret = self.sudo().get_param("twilio_api_secret")
            if not account_sid or not (auth_token or (key and secret)):
                raise ValidationError("Configure the Account SID and an Auth Token or API key pair.")
            # Keep existing account credentials for installations with a
            # restricted Voice SDK key. Keys alone suffice for discovery.
            username, password = (account_sid, auth_token) if auth_token else (key, secret)
            client = Client(username, password, account_sid=account_sid,
                            http_client=TwilioHttpClient(timeout=15))
            twilio_region = self.sudo().get_param("twilio_region")
            if twilio_region:
                client.region = twilio_region
            twilio_edge = self.sudo().get_param("twilio_edge")
            if twilio_edge:
                client.edge = twilio_edge
            client.http_client.logger.setLevel(TWILIO_LOG_LEVEL)
            return client
        except Exception as e:
            if "Credentials are required" in str(e):
                raise ValidationError("Set Twilio API keys first!")
            else:
                raise

    def action_twilio_preview(self):
        """Read only the first page of each API, without invoking sync hooks."""
        self.ensure_one()
        self.check_access('write')
        client = self.get_client()
        messaging = self.get_client()
        # The default US1 Messaging and Content hosts do not use the
        # selected Voice edge. Keep explicit non-US data regions intact.
        if messaging.region == 'us1':
            messaging.edge = messaging.region = None
        probes = (
            ('Numbers', lambda: client.incoming_phone_numbers),
            ('TwiML Apps', lambda: client.applications),
            ('SIP domains', lambda: client.sip.domains),
            ('Caller IDs', lambda: client.outgoing_caller_ids),
            ('Messaging Services', lambda: messaging.messaging.v1.services),
            ('WhatsApp senders', lambda: messaging.messaging.v2.channels_senders),
            ('Content templates', lambda: messaging.content.v1.contents),
        )
        lines = []
        unavailable = False
        for label, resource in probes:
            try:
                filters = {'channel': 'whatsapp'} if label == 'WhatsApp senders' else {}
                items = resource().list(limit=51, page_size=51, **filters)
                result = str(len(items)) if len(items) <= 50 else '50+'
            except Exception as exc:
                unavailable = True
                result = 'Unavailable (%s)' % (getattr(exc, 'code', None) or type(exc).__name__)
            lines.append('%s — %s' % (label, result))
        if not self.sudo().auth_token:
            lines.append('Add the account Auth Token to verify webhooks before syncing.')
            unavailable = True
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'title': 'Twilio account preview (read only)',
            'message': ' · '.join(lines), 'sticky': True,
            'type': 'warning' if unavailable else 'success',
        }}

    def sync(self):
        self.check_access('write')
        if not (
            self.sudo().get_param("account_sid")
            and self.sudo().get_param("auth_token")
        ):
            raise ValidationError("You must set account SID and Auth token!")
        api_url_check = self.check_api_url()
        if api_url_check:
            raise ValidationError(api_url_check)
        try:
            self.env["connect.twilio.twiml"].sync()
            self.env["connect.twilio.domain"].sync()
            self.env["connect.twilio.number"].sync()
            self.env["connect.twilio.outgoing_callerid"].sync()
            self.env["connect.whatsapp_sender"].sync()
            self.env["connect.message_content_template"].sync()
            self.connect_notify("Twilio account synced successfully", title="Sync Complete")
        except Exception as e:
            if 'errors/20003' in str(e):
                raise ValidationError(
                    'Error authenticating requests to the Twilio API! Check your Auth Key!'
                )
            else:
                raise

    def compute_sip_uri(self, user):
        agent = user.connect_user
        suffix = '?X-AUTOANSWER=TRUE' if agent.twilio_sip_auto_answer else ''
        return 'sip:%s%s' % (agent.uri, suffix)

    @api.constrains('twilio_amd', 'twilio_amd_timeout')
    def _check_twilio_detection(self):
        for rec in self:
            if rec.twilio_amd and rec.twilio_amd != 'off' and not 3 <= rec.twilio_amd_timeout <= 60:
                raise ValidationError('Twilio detection timeout must be between 3 and 60 seconds.')

    def _twilio_number_options(self, status_url):
        options = {'status_callback': status_url,
                   'status_callback_event': 'initiated ringing answered completed'}
        mode = self.get_param('twilio_amd')
        if mode and mode != 'off':
            if not self.get_param('twilio_verify_requests') or not self.sudo().get_param('auth_token'):
                raise ValidationError('Configure the Auth Token and enable request verification before using AMD.')
            options.update(
                machine_detection=mode, machine_detection_timeout=self.get_param('twilio_amd_timeout'),
                amd_status_callback=urljoin(self.get_param('api_url'), 'twilio/webhook/amd#e=%s&rp=ct,rt,5xx&rc=2'
                                            % self.get_param('twilio_edge')),
                amd_status_callback_method='POST')
        return options

    def get_external_call_route(self, number, callerId, status_url):
        response = VoiceResponse()
        dial = response.dial(caller_id=callerId, time_limit=int(self.get_param('call_duration_limit')))
        dial.number(number, **self._twilio_number_options(status_url))
        return response.to_xml()

    @api.model
    def originate_call(self, number, res_model=None, res_id=None, user=None, whatsapp_call=False, **kwargs):
        # Dispatch by the user's click-to-call provider; fall through to
        # other installed telephony modules when it is not Twilio.
        if self._get_originate_provider(user) != 'twilio':
            return super().originate_call(
                number, res_model=res_model, res_id=res_id, user=user,
                whatsapp_call=whatsapp_call, **kwargs)
        number = strip_number(number)
        if whatsapp_call and not re.fullmatch(r'[1-9][0-9]{6,14}', number or ''):
            raise ValidationError('WhatsApp calling requires an international phone number.')
        if len(number) > MAX_EXTEN_LEN:
            number = "+{}".format(number)
        client = self.get_client()
        partner_id = False
        obj = self.env[res_model].browse(res_id) if res_model and res_id else False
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
        if not user:
            user = self.env.user
        if not user.connect_user:
            raise ValidationError("User does not have a SIP username defined!")
        first_flow = self.env['connect.twilio.user_callflow'].search([
            ('user', '=', user.connect_user.id),
            ('callflow_type', 'in', ['client', 'sip'])
        ], order='prio', limit=1)
        if first_flow.callflow_type == 'sip':
            to = self.compute_sip_uri(user)
        else:
            to = (
                "client:{}?autoAnswer=yes&Partner={}&CallerName={}".format(
                    user.connect_user.uri,
                    partner_id or '',
                    caller_name or ''
                )
            )
        if "client:" in to:
            # The widget labels the call from this parameter -- and reads the
            # whatsapp: prefix as "show the WhatsApp badge". The plus is
            # dropped because it decodes as a space in a query string.
            display_number = (number or '').replace("+", "")
            if whatsapp_call:
                display_number = "whatsapp:{}".format(display_number)
            to += "&From={}".format(display_number)
        exten = self.env["connect.twilio.exten"].search(
            [("number", "=", number)], limit=1
        )
        api_url = self.sudo().get_param("api_url")
        edge = (
            self.twilio_edge
            or self.env['connect.settings'].get_param('twilio_edge')
        )
        status_url = urljoin(
            api_url, "twilio/webhook/callstatus#e={}".format(edge)
        )
        if exten and not whatsapp_call:
            # An extension-less caller must still present an identity: an
            # empty caller ID makes Twilio substitute an arbitrary number.
            callerId = user.connect_user.twilio_caller_id()
            # Rendering the destination dialplan is system work: it reads the
            # callee's connect.user, which the record rules keep private to
            # its owner. Without sudo, calling a colleague's extension fails
            # with an AccessError on connect.user.
            twiml = exten.sudo().render(request={'Caller': callerId, 'Called': number})
        else:
            if whatsapp_call:
                message_id = kwargs.get('twilio_message_id')
                if message_id:
                    if type(message_id) is not int or user != self.env.user:
                        raise ValidationError('Call from your own WhatsApp message card.')
                    message = self.env['connect.message'].browse(message_id).exists()
                    if not message or message.from_number != number:
                        raise ValidationError('The recipient does not match the WhatsApp message.')
                    sender = message._twilio_reply_sender()
                else:
                    sender = self.env['connect.whatsapp_sender'].get_default_sender(user.connect_user)
                twiml = dial_whatsapp(self.env, sender, number, status_url)
                callerId = 'whatsapp:' + sender.number
            else:
                default_number = self.env[
                    "connect.twilio.outgoing_callerid"
                ].search([("is_default", "=", True)], limit=1)
                if user.connect_user.twilio_outgoing_callerid:
                    callerId = user.connect_user.twilio_outgoing_callerid.number
                else:
                    callerId = default_number.number
                twiml = self.get_external_call_route(
                    number, callerId, status_url
                )
        if (not exten and not whatsapp_call and self.sudo().get_param('twilio_conferences')
                and self.sudo().get_param('twilio_conference_outbound')):
            self.env['connect.twilio.conference'].sudo()._outgoing(
                user.connect_user.sudo(), number, callerId, partner_id, to)
            return
        record = user.connect_user.record_calls
        record_status_url = urljoin(
            api_url, "twilio/webhook/recordingstatus#e={}".format(edge)
        )
        # The leg created here is an ordinary voice call to the agent's
        # browser client; only the TwiML it executes talks WhatsApp. A
        # "whatsapp:" caller ID is meaningless as the From of that voice leg
        # -- Twilio accepted the create but reported From=None and killed the
        # call as busy in the same second, so the <WhatsApp> verb never ran
        # and a WhatsApp click-to-call silently did nothing. Keep the
        # whatsapp: identity inside <Dial callerId="...">, and present a real
        # voice caller ID on the outer leg.
        client_leg_caller_id = callerId
        if whatsapp_call and str(callerId or '').startswith('whatsapp:'):
            client_leg_caller_id = (
                user.connect_user.twilio_outgoing_callerid.number
                or self.env['connect.twilio.outgoing_callerid'].search(
                    [('is_default', '=', True)], limit=1).number
                or user.connect_user.twilio_caller_id()
            )
        debug(self, 'Originate destination TwiML: {}'.format(twiml))
        channel = client.calls.create(
            twiml=twiml,
            to=to,
            from_=client_leg_caller_id,
            status_callback=status_url,
            record=record,
            recording_channels="dual",
            recording_status_callback=record_status_url,
            recording_status_callback_event=["completed"],
            status_callback_event=["initiated", "ringing", "answered", "completed"],
        )
        self.env['connect.channel'].sudo()._twilio_originated(
            channel.sid, {
                "to": to.split('?', 1)[0],
                "technical_direction": "outbound-api",
                # Only this leg knows the call is WhatsApp: its From is a
                # plain voice caller ID and its To is the agent's client:
                # URI, so the status webhook can only report a phone leg.
                # The ledger takes the call's type from here.
                "call_type": 'whatsapp' if whatsapp_call else 'phone',
                "caller_user": user.id,
                "caller_pbx_user": user.connect_user.id,
                "partner": partner_id,
                "called": number,
                "caller": callerId,
            }
        )

    @api.onchange('twilio_region')
    def _reset_twilio_edge(self):
        if self.twilio_region == 'us1':
            self.twilio_edge = 'ashburn'
        elif self.twilio_region == 'ie1':
            self.twilio_edge = 'dublin'
        elif self.twilio_region == 'au1':
            self.twilio_edge = 'sydney'

    def get_twilio_balance(self):
        """Fetch current Twilio account balance"""
        try:
            client = self.get_client()
            try:
                balance_item = client.api.v2010.account.balance.fetch()
                currency = getattr(balance_item, 'currency', 'USD')
                balance_value = getattr(balance_item, 'balance', '0.00')
                balance = "${} {}".format(balance_value, currency)
            except Exception as balance_error:
                if (
                    '20404' in str(balance_error)
                    or 'not found' in str(balance_error).lower()
                ):
                    balance = "Balance API not available for this account"
                    self.set_param('twilio_balance', balance)
                    self.connect_notify(
                        "Twilio Balance: {}. The balance endpoint may not be "
                        "available for your account type or region.".format(
                            balance
                        ),
                        title="Balance Info",
                    )
                    return balance
                else:
                    raise balance_error
            self.set_param('twilio_balance', balance)
            self.connect_notify(
                "Twilio Balance: {}".format(balance), title="Balance Update"
            )
            return balance
        except Exception as e:
            error_msg = "Failed to fetch Twilio balance: {}".format(str(e))
            self.connect_notify(error_msg, title="Balance Error", warning=True)
            raise ValidationError(error_msg)

    def write(self, vals):
        if self.env.context.get("skip_protected_fields"):
            return super(Settings, self).write(vals)
        res = super(Settings, self).write(vals)
        changed_fields = {}
        for field_name in TWILIO_PROTECTED_FIELDS:
            if vals.get(field_name):
                changed_fields.update(
                    {
                        field_name.replace("display_", ""): vals.get(
                            field_name
                        ),
                        field_name: "*" * len(vals.get(field_name)),
                    }
                )
        if changed_fields:
            self.with_context(
                skip_protected_fields=True
            ).sudo().write(changed_fields)
        if release.version_info[0] >= 17:
            self.env.registry.clear_cache()
        else:
            self.clear_caches()
