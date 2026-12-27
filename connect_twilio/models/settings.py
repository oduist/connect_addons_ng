# -*- coding: utf-8 -*-
import logging
import re
from functools import lru_cache
from urllib.parse import quote, urljoin, urlparse

from odoo import fields, models, api, release
from odoo.exceptions import ValidationError
from twilio.rest import Client
from twilio.twiml.voice_response import VoiceResponse
from .twilio_api import (
    TwilioTransport, account_sid, messaging_client, paid_request, request, require_admin, valid_sid, verified_callbacks,
)

from odoo.addons.connect.models.shared_defaults import install_column_defaults
from .whatsapp import dial_whatsapp

_logger = logging.getLogger(__name__)


MAX_EXTEN_LEN = 4

TWILIO_PROTECTED_FIELDS = [
    "display_auth_token",
    "display_twilio_api_secret",
    "display_twilio_sms_ie_secret",
    "display_twilio_webhook_secret",
    "display_twilio_webhook_next_secret",
    "display_aws_secret_access_key",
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
    pattern = r"[\s().\-+]"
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
    display_auth_token = fields.Char(copy=False, groups='connect.group_admin')
    twilio_api_key = fields.Char()
    twilio_api_secret = fields.Char(groups="base.group_erp_manager")
    display_twilio_api_secret = fields.Char(copy=False, groups='connect.group_admin')
    twilio_sms_ie_key = fields.Char('IE1 SMS API Key SID', groups='connect.group_admin', copy=False)
    twilio_sms_ie_secret = fields.Char(groups='base.group_erp_manager', copy=False)
    display_twilio_sms_ie_secret = fields.Char('IE1 SMS API Key Secret', groups='connect.group_admin', copy=False)
    twilio_balance = fields.Char(readonly=True)
    twilio_region = fields.Selection([
        ('us1', 'US East (Virginia)'),
        ('ie1', 'Ireland (Dublin)'),
        ('au1', 'Australia (Sydney)'),
    ], default='us1', required=True)
    twilio_edge = fields.Selection(
        selection=TWILIO_EDGES, required=True, default='ashburn'
    )
    twilio_auto_sync = fields.Boolean(default=False)
    twilio_verify_requests = fields.Boolean(
        default=True, string="Verify Twilio Requests"
    )
    twilio_signature_mode = fields.Selection([
        ('token', 'Account Auth Token'), ('mixed', 'Auth Token and shared keys'),
        ('shared', 'Shared keys only')], default='token', string='Webhook signing')
    twilio_signature_algorithm = fields.Selection([
        ('HMAC_SHA256', 'HMAC-SHA256'), ('HMAC_SHA1', 'HMAC-SHA1')],
        default='HMAC_SHA256', string='Shared key algorithm')
    twilio_webhook_key = fields.Char('Shared key ID', groups='connect.group_admin')
    twilio_webhook_secret = fields.Char(groups='base.group_erp_manager', copy=False)
    display_twilio_webhook_secret = fields.Char('Shared key secret', groups='connect.group_admin', copy=False)
    twilio_webhook_next_key = fields.Char('Rotation key ID', groups='connect.group_admin')
    twilio_webhook_next_secret = fields.Char(groups='base.group_erp_manager', copy=False)
    display_twilio_webhook_next_secret = fields.Char('Rotation key secret', groups='connect.group_admin', copy=False)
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
        help="Read each verified Twilio leg after it ends and show the total connectivity charge in the call."
    )

    @api.constrains('twilio_webhook_key', 'twilio_webhook_next_key', 'twilio_verify_requests', 'twilio_signature_mode')
    def _check_twilio_shared_keys(self):
        for rec in self:
            if rec.twilio_webhook_key and rec.twilio_webhook_key == rec.twilio_webhook_next_key:
                raise ValidationError('Use a different shared key ID for rotation.')
            if rec.twilio_signature_mode in ('mixed', 'shared') and not rec.twilio_verify_requests:
                raise ValidationError('Enable request verification before using shared keys.')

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
        if account_sid and auth_token:
            return (account_sid, auth_token)
        # REST also runs on an API key pair alone. Its recordings need it too.
        key, secret = settings.get_param('twilio_api_key'), settings.get_param('twilio_api_secret')
        if account_sid and key and secret:
            return (key, secret)
        return super().get_media_auth(media_url)

    @api.model
    def get_client(self):
        return self._twilio_client()

    @api.model
    def _twilio_client(self, *, ie_sms=False, migration=False):
        try:
            # connect.settings is admin-only; credentials are read with sudo()
            # below, so no caller-level model access check is needed here.
            account_sid = self.sudo().get_param("account_sid")
            auth_token = self.sudo().get_param("auth_token")
            key = self.sudo().get_param("twilio_api_key")
            secret = self.sudo().get_param("twilio_api_secret")
            selected = self.sudo().get_param('twilio_region')
            if ie_sms:
                regional = self.sudo().get_param('twilio_sms_ie_key')
                if regional:
                    key = regional
                    secret = self.sudo().get_param('twilio_sms_ie_secret')
                if (not valid_sid(key, 'SK') or not secret or
                        (not migration and selected != 'ie1') or (migration and (selected != 'us1' or not regional))):
                    raise ValidationError('Configure the IE1 API Key SID and Secret for regional SMS.')
            if not account_sid or not (auth_token or (key and secret)):
                raise ValidationError("Configure the Account SID and an Auth Token or API key pair.")
            # Keep existing account credentials for installations with a
            # restricted Voice SDK key. Keys alone suffice for discovery.
            username, password = (account_sid, auth_token) if auth_token else (key, secret)
            if ie_sms:
                username, password = key, secret
            client = Client(username, password, account_sid=account_sid,
                            http_client=TwilioTransport(timeout=15))
            twilio_region = 'ie1' if ie_sms else selected
            if twilio_region:
                client.region = twilio_region
            twilio_edge = 'dublin' if ie_sms else self.sudo().get_param("twilio_edge")
            if twilio_edge:
                client.edge = twilio_edge
            return client
        except Exception as e:
            if "Credentials are required" in str(e):
                raise ValidationError("Set Twilio API keys first!")
            else:
                raise

    def action_twilio_preview(self):
        """Read only the first page of each API, without invoking sync hooks."""
        self.ensure_one()
        require_admin(self)
        client = self.get_client()

        @lru_cache(maxsize=1)
        def for_messaging():
            # Regional credentials are optional for a Voice-only account.
            return messaging_client(self, services=True)

        probes = (
            ('Numbers', lambda: client.incoming_phone_numbers),
            ('TwiML Apps', lambda: client.applications),
            ('SIP domains', lambda: client.sip.domains),
            ('Caller IDs', lambda: client.outgoing_caller_ids),
            ('Messaging Services', lambda: for_messaging().messaging.v1.services),
            ('WhatsApp senders', lambda: for_messaging().messaging.v2.channels_senders),
            ('Content templates', lambda: for_messaging().content.v1.contents),
        )
        lines = []
        unavailable = False
        for label, resource in probes:
            if ((self.twilio_region != 'us1' and label in ('Caller IDs', 'WhatsApp senders', 'Content templates'))
                    or (self.twilio_region == 'au1' and label == 'Messaging Services')):
                lines.append('%s — skipped in %s' % (label, self.twilio_region.upper()))
                continue
            try:
                filters = {'channel': 'whatsapp'} if label == 'WhatsApp senders' else {}
                page = resource().page(page_size=50, **filters)
                count = len(list(page))
                result = str(count) + ('+' if page.next_page_url else '')
            except Exception as exc:
                unavailable = True
                code = str(getattr(exc, 'code', ''))
                result = 'Unavailable (%s)' % (code if code.isdecimal() else type(exc).__name__)
            lines.append('%s — %s' % (label, result))
        try:
            verified_callbacks(self.env)
        except ValidationError:
            lines.append('Configure webhook signing before publishing routes.')
            unavailable = True
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'title': 'Twilio account preview (read only)',
            'message': ' · '.join(lines), 'sticky': True,
            'type': 'warning' if unavailable else 'success',
        }}

    def sync(self):
        """Keep older callers read-only until an administrator confirms the review."""
        return self._twilio_open_catalog('all')

    def compute_sip_uri(self, user):
        agent = user.connect_user
        suffix = '?X-AUTOANSWER=TRUE' if agent.twilio_sip_auto_answer else ''
        return 'sip:%s%s' % (agent.uri, suffix)

    @api.constrains('twilio_amd', 'twilio_amd_timeout', 'twilio_verify_requests')
    def _check_twilio_detection(self):
        for rec in self:
            if not rec.twilio_amd or rec.twilio_amd == 'off':
                continue
            if not 3 <= rec.twilio_amd_timeout <= 60:
                raise ValidationError('Twilio detection timeout must be between 3 and 60 seconds.')
            if not rec.twilio_verify_requests:
                raise ValidationError('Enable request verification before using answering machine detection.')

    def _twilio_detection_ready(self):
        # Settings saved before the check above, or a credential removed
        # later, must not stop every customer call. Skip the billed option.
        try:
            verified_callbacks(self.env)
        except ValidationError:
            _logger.warning('Twilio answering machine detection skipped: request verification is not configured.')
            return False
        return True

    def _twilio_number_options(self, status_url, destination=None):
        options = {'status_callback': status_url,
                   'status_callback_event': 'initiated ringing answered completed'}
        options.update(self._twilio_byoc(destination))
        mode = self.get_param('twilio_amd')
        if mode and mode != 'off' and self._twilio_detection_ready():
            options.update(
                machine_detection=mode, machine_detection_timeout=self.get_param('twilio_amd_timeout'),
                amd_status_callback=urljoin(self.get_param('api_url'), 'twilio/webhook/amd#e=%s&rp=ct,rt,5xx&rc=2'
                                            % self.get_param('twilio_edge')),
                amd_status_callback_method='POST')
        return options

    def get_external_call_route(self, number, callerId, status_url):
        response = VoiceResponse()
        dial = response.dial(caller_id=callerId, time_limit=int(self.get_param('call_duration_limit')))
        dial.number(number, **self._twilio_number_options(status_url, number))
        return response.to_xml()

    @api.model
    def originate_call(self, number, res_model=None, res_id=None, user=None, whatsapp_call=False, **kwargs):
        # Dispatch by the user's click-to-call provider; fall through to
        # other installed telephony modules when it is not Twilio.
        if self._get_originate_provider(user) != 'twilio':
            return super().originate_call(
                number, res_model=res_model, res_id=res_id, user=user,
                whatsapp_call=whatsapp_call, **kwargs)
        dialed = re.sub(r'[\s().-]', '', number) if isinstance(number, str) else ''
        # Extension 0100 is not extension 100. Only a phone number loses its leading zeros.
        internal = (not whatsapp_call and dialed.isdecimal() and len(dialed) <= MAX_EXTEN_LEN
                    and self.env['connect.twilio.exten'].search_count([('number', '=', dialed)], limit=1))
        number = dialed if internal else strip_number(number)
        if not number:
            raise ValidationError('Enter a phone number to call.')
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
        elif not (user.connect_user.client_enabled and user.connect_user.username and user.connect_user.domain):
            # Twilio accepts an unregistered client, even client:False@False, and silently rings nobody.
            raise ValidationError('Set a Twilio username and SIP domain and enable a phone for this user first.')
        else:
            to = (
                "client:{}?autoAnswer=yes&Partner={}&CallerName={}".format(
                    user.connect_user.uri,
                    partner_id or '',
                    # The browser SDK splits this query on & and =, then
                    # percent-decodes each value.
                    quote(caller_name or '', safe='')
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
                callerId = self.env['connect.twilio.outgoing_callerid']._active(
                    user.connect_user.twilio_outgoing_callerid).number
                if not callerId:
                    raise ValidationError('Select a caller ID from the active account.')
                twiml = self.get_external_call_route(
                    number, callerId, status_url
                )
        if (not exten and not whatsapp_call and self.sudo().get_param('twilio_conferences')
                and self.sudo().get_param('twilio_conference_outbound')):
            self.env['connect.twilio.conference'].sudo()._outgoing(
                user.connect_user.sudo(), number, callerId, partner_id, to)
            return
        record = user.connect_user.record_calls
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
                self.env['connect.twilio.outgoing_callerid']._active(user.connect_user.twilio_outgoing_callerid).number
                or user.connect_user.twilio_caller_id()
            )
        account = account_sid(self.env)
        payload = dict(
            twiml=twiml,
            to=to,
            from_=client_leg_caller_id,
            status_callback=status_url,
            record=record,
            **(self.sudo()._twilio_capture_options() if record else {}),
            status_callback_event=["initiated", "ringing", "answered", "completed"],
        )

        def create_call():
            call = request('call creation', client.calls.create, **payload)
            if not valid_sid(call.sid, 'CA') or call.account_sid != account:
                raise ValidationError('Twilio did not confirm the call. Check the call log before retrying.')
            return {'sid': call.sid}

        receipt = paid_request(self.env, 'CreateCall', (user.id, res_model, res_id, partner_id),
                               payload, create_call)
        self.env['connect.channel'].sudo()._twilio_originated(
            receipt['sid'], {
                "to": to.split('?', 1)[0],
                "twilio_byoc_sid": self._twilio_byoc(number).get('byoc') if not whatsapp_call and not exten else False,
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
        """Show the currency of this account, without forwarding remote error text."""
        self.ensure_one()
        require_admin(self)
        account = account_sid(self.env)
        item = request('account balance', self.get_client().api.v2010.account.balance.fetch, allow_missing=True)
        if item is None:
            balance = 'Balance API not available for this account'
        elif (item.account_sid != account or not re.fullmatch(r'[A-Z]{3}', item.currency or '')
              or not re.fullmatch(r'-?[0-9]+(?:\.[0-9]+)?', str(item.balance))):
            raise ValidationError('Twilio returned an unexpected balance or account.')
        else:
            balance = '%s %s' % (item.balance, item.currency)
        self.twilio_balance = balance
        self.connect_notify('Twilio Balance: ' + balance, title='Balance Update')
        return balance

    def _twilio_mask(self, vals):
        """Keep submitted credentials out of display columns, including during create."""
        vals = dict(vals)
        secrets = {}
        if ('aws_access_key_id' in vals and 'aws_secret_access_key' not in vals
                and any(rec.aws_access_key_id != vals['aws_access_key_id'] for rec in self)
                and not (vals.get('display_aws_secret_access_key') or '').strip('*')):
            # An old masked secret must never be submitted with a new access key ID.
            vals['display_aws_secret_access_key'] = False
        if 'account_sid' in vals and any(rec.account_sid != vals['account_sid'] for rec in self):
            # A new account can be configured in one save, but must never
            # inherit either half of the regional credentials.
            if not (vals.get('display_twilio_sms_ie_secret') or '').strip('*'):
                vals['twilio_sms_ie_key'] = False
                vals['display_twilio_sms_ie_secret'] = False
            elif not vals.get('twilio_sms_ie_key'):
                raise ValidationError('Enter the new account’s IE1 key SID and secret together.')
        for prefix in ('twilio_webhook_', 'twilio_webhook_next_', 'twilio_sms_ie_'):
            key, display = prefix + 'key', 'display_' + prefix + 'secret'
            if (key in vals and any(rec[key] != vals[key] for rec in self)
                    and not (vals.get(display) or '').strip('*')):
                vals[display] = False
        for display in TWILIO_PROTECTED_FIELDS:
            if display in vals:
                value = vals[display] or False
                if value and not value.strip('*'):
                    # Do not replace a real credential with the placeholder.
                    vals.pop(display)
                    continue
                secrets[display.removeprefix('display_')] = value
                vals[display] = '****' if value else False
        return vals, secrets

    def _twilio_store_secrets(self, secrets):
        if secrets:
            # The normal create/write already authorized the display fields.
            # Only the matching credentials need elevated access.
            super(Settings, self.sudo().with_context(skip_protected_fields=True)).write(secrets)
        for rec in self.sudo():
            if (bool(rec.twilio_sms_ie_key) != bool(rec.twilio_sms_ie_secret)
                    or rec.twilio_sms_ie_key and not valid_sid(rec.twilio_sms_ie_key, 'SK')):
                raise ValidationError('Enter the dedicated IE1 SMS API Key SID and Secret together, or clear both.')
            if rec.twilio_signature_mode in ('mixed', 'shared') and (
                    not rec.twilio_webhook_key or not rec.twilio_webhook_secret
                    or bool(rec.twilio_webhook_next_key) != bool(rec.twilio_webhook_next_secret)
                    or rec.twilio_signature_mode == 'mixed' and not rec.auth_token):
                raise ValidationError('Complete the webhook key and secret pairs. Mixed mode also needs an Auth Token.')

    @api.model_create_multi
    def create(self, vals_list):
        masked = [self._twilio_mask(values) for values in vals_list]
        records = super().create([values for values, _ in masked])
        for record, (_, secrets) in zip(records, masked):
            record._twilio_store_secrets(secrets)
        return records

    def write(self, vals):
        vals, secrets = self._twilio_mask(vals)
        if any(key in vals and any(rec[key] != vals[key] for rec in self)
               for key in ('account_sid', 'twilio_region')):
            vals['twilio_balance'] = False
            vals['twilio_service_inventory'] = False
            vals.update(self._twilio_empty_history_filters())
            vals.setdefault('twilio_service_lookup', False)
            vals.setdefault('twilio_short_code_filter', False)
            vals.setdefault('twilio_short_label_filter', False)
            vals.setdefault('twilio_message_fallback_url', False)
            vals.setdefault('twilio_message_service_sid', False)
        result = super().write(vals)
        if secrets or set(vals).intersection({
                'twilio_signature_mode', 'auth_token', 'twilio_sms_ie_key', 'twilio_sms_ie_secret',
                'twilio_webhook_key', 'twilio_webhook_secret',
                'twilio_webhook_next_key', 'twilio_webhook_next_secret'}):
            self._twilio_store_secrets(secrets)
        if release.version_info[0] >= 20:
            self.env.transaction.invalidate_ormcache()
        elif release.version_info[0] >= 17:
            self.env.registry.clear_cache()
        else:
            self.clear_caches()
        return result
