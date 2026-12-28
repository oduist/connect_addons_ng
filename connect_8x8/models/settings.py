# -*- coding: utf-8 -*-
import json
import logging
import re
import secrets
from urllib.parse import urljoin

import requests

from odoo import fields, models, api, release
from odoo.exceptions import AccessError, ValidationError

from odoo.addons.connect.models.res_partner import format_number
from odoo.addons.connect.models.settings import debug
from odoo.addons.connect.models.shared_defaults import install_column_defaults

from .callflow_response import Callflow, apply_say_voice, pretty_json
from .utils import strip_number, to_e164, format_eightx8_debug_payload


logger = logging.getLogger(__name__)

MAX_EXTEN_LEN = 4

EIGHTX8_PROTECTED_FIELDS = [
    'display_eightx8_api_key',
]

# Voice has a single global host; SMS is regional (sms.8x8.com,
# sms.8x8.uk, sms.us.8x8.com, sms.8x8.id).
EIGHTX8_VOICE_API_URL = 'https://voice.8x8.com'
EIGHTX8_SMS_API_URL = 'https://sms.8x8.com'
EIGHTX8_SYSTEM_VOICE_DEFAULT = 'en-US-Neural2-C'
# Voice webhook types registered on the voice subaccount and the Odoo
# route each one points at (ADR-170).
EIGHTX8_VOICE_WEBHOOKS = (
    ('VCA', 'voice/action'),
    ('VCS', 'voice/status'),
    ('VSS', 'voice/summary'),
    ('VRU', 'voice/recording'),
)
# SMS webhook types registered on the account for the SMS subaccount.
EIGHTX8_SMS_WEBHOOKS = (
    ('MO', 'sms/inbound'),
    ('DR', 'sms/status'),
)


def format_connect_response(text):
    if not isinstance(text, str):
        text = str(text)
    return text


class Settings(models.Model):
    _inherit = 'connect.settings'

    def init(self):
        super().init()
        install_column_defaults(self, (
            'eightx8_system_voice', 'eightx8_bridge_callerid'))

    # Never grant this to connect.group_webhook: the webhook user is the
    # identity of all public webhook controllers, and get_param() returns
    # groups-restricted fields to group members (ADR-025).
    eightx8_api_key = fields.Char(groups='base.group_erp_manager')
    display_eightx8_api_key = fields.Char(string='8x8 API Key')
    # 8x8 scopes every product endpoint by subaccount, and voice needs a
    # voice subaccount while SMS uses an SMS subaccount.
    eightx8_voice_subaccount_id = fields.Char(string='Voice Subaccount ID')
    eightx8_sms_subaccount_id = fields.Char(
        string='SMS Subaccount ID',
        help='Subaccount used to send SMS. Leave empty to disable messaging.')
    # SMS webhooks are configured at account level; the account id is only
    # needed to register them from Odoo.
    eightx8_account_id = fields.Char(
        string='Account ID',
        help='8x8 Connect account ID. Needed only to register the SMS '
             'webhooks automatically; without it configure them in the '
             '8x8 Connect portal.')
    # 8x8 SMS accepts an alphanumeric sender ID (up to 11 characters) or a
    # number; this is the sender used when the user has no 8x8 caller ID.
    eightx8_sms_sender = fields.Char(
        string='Default SMS Sender',
        help='Sender shown on outgoing SMS when the user has no 8x8 '
             'outgoing caller ID: an alphanumeric sender ID (up to 11 '
             'characters, where the destination country allows it) or a '
             'number in E.164 form. Falls back to the default caller ID.')
    eightx8_voice_api_url = fields.Char(
        string='Voice API URL', default=EIGHTX8_VOICE_API_URL)
    eightx8_sms_api_url = fields.Char(
        string='SMS API URL', default=EIGHTX8_SMS_API_URL,
        help='Regional SMS host: sms.8x8.com (Asia Pacific), sms.8x8.uk '
             '(Europe), sms.us.8x8.com (North America), sms.8x8.id '
             '(Indonesia).')
    # Shared secret 8x8 presents on every webhook, as ?token= in the URL
    # and as the static Authorization header value registered with the
    # webhook. 8x8 does not sign webhooks, so this token plus HTTPS is the
    # trust boundary (ADR-170).
    eightx8_webhook_token = fields.Char(
        groups='connect.group_admin',
        default=lambda self: secrets.token_urlsafe(32))
    eightx8_verify_requests = fields.Boolean(
        default=True, string='Verify 8x8 Requests')
    eightx8_auto_sync = fields.Boolean(default=True)
    eightx8_system_voice = fields.Char(
        default=EIGHTX8_SYSTEM_VOICE_DEFAULT, required=True,
        string='System Voice',
        help='Speech profile code added to every say action without its '
             'own voice (for example en-GB-Emma, en-US-Neural2-C). Sync '
             'the account to refresh the list of available profiles.')
    eightx8_speech_profiles = fields.Text(readonly=True)
    eightx8_speech_profiles_display = fields.Text(
        compute='_compute_eightx8_speech_profiles_display',
        string='Available Voices')
    eightx8_bridge_callerid = fields.Selection([
        ('virtual_number', 'The dialled 8x8 number'),
        ('caller', "The caller's number"),
    ], default='virtual_number', required=True, string='Bridged Leg Caller ID',
        help='Caller ID shown to a user when an incoming call is connected '
             'to their phone. 8x8 only accepts whitelisted numbers as the '
             'source of a call: the subaccount virtual numbers always '
             'work, passing the original caller number requires 8x8 to '
             'whitelist caller ID pass-through on the account.')
    # These URLs contain the webhook token. get_param() is open to every
    # employee and only withholds fields restricted to a group.
    eightx8_voice_action_url = fields.Char(
        compute='_compute_eightx8_urls', groups='connect.group_admin')
    eightx8_voice_status_url = fields.Char(
        compute='_compute_eightx8_urls', groups='connect.group_admin')
    eightx8_voice_summary_url = fields.Char(
        compute='_compute_eightx8_urls', groups='connect.group_admin')
    eightx8_voice_recording_url = fields.Char(
        compute='_compute_eightx8_urls', groups='connect.group_admin')
    eightx8_sms_inbound_url = fields.Char(
        compute='_compute_eightx8_urls', groups='connect.group_admin')
    eightx8_sms_dlr_url = fields.Char(
        compute='_compute_eightx8_urls', groups='connect.group_admin')
    eightx8_webhooks_status = fields.Text(readonly=True)

    # -- URLs & helpers ----------------------------------------------------

    @api.model
    def _eightx8_require_admin(self):
        if not (self.env.su or self.env.user.has_group('connect.group_admin')):
            raise AccessError('Only a Connect administrator can manage 8x8.')

    @api.private
    @api.model
    def get_eightx8_webhook_url(self, endpoint):
        """Absolute webhook URL with the shared token, for the 8x8 side."""
        api_url = self.sudo().get_param('api_url') or ''
        url = urljoin(api_url, '8x8/webhook/{}'.format(endpoint))
        token = self.sudo().get_param('eightx8_webhook_token') or ''
        if token:
            url = '{}?token={}'.format(url, token)
        return url

    def _compute_eightx8_urls(self):
        for rec in self:
            rec.eightx8_voice_action_url = rec.get_eightx8_webhook_url('voice/action')
            rec.eightx8_voice_status_url = rec.get_eightx8_webhook_url('voice/status')
            rec.eightx8_voice_summary_url = rec.get_eightx8_webhook_url('voice/summary')
            rec.eightx8_voice_recording_url = rec.get_eightx8_webhook_url('voice/recording')
            rec.eightx8_sms_inbound_url = rec.get_eightx8_webhook_url('sms/inbound')
            rec.eightx8_sms_dlr_url = rec.get_eightx8_webhook_url('sms/status')

    def _compute_eightx8_speech_profiles_display(self):
        for rec in self:
            profiles = rec._get_eightx8_speech_profiles()
            rec.eightx8_speech_profiles_display = '\n'.join(
                '{} ({}, {})'.format(
                    p.get('speechProfileCode'), p.get('localeCode'),
                    p.get('gender'))
                for p in profiles) or 'Sync the account to list the voices.'

    @api.model
    def _get_eightx8_speech_profiles(self):
        raw = self.sudo().get_param('eightx8_speech_profiles')
        if not raw:
            return []
        try:
            data = json.loads(raw)
        except ValueError:
            return []
        return data if isinstance(data, list) else []

    @api.model
    def eightx8_get_system_voice(self):
        return (self.sudo().get_param('eightx8_system_voice')
                or EIGHTX8_SYSTEM_VOICE_DEFAULT)

    @api.model
    def _eightx8_user_voice(self, voice):
        """The user's voice when 8x8 knows it, else the system voice.

        connect.user.voice is shared by all providers. 8x8 rejects the
        whole callflow for a name such as "Woman" or "Polly.Joanna".
        """
        codes = {p.get('speechProfileCode') for p in self._get_eightx8_speech_profiles()}
        known = voice in codes if codes else re.match(
            r'^[a-z]{2,3}-[A-Z]{2}-\w', voice or '')
        return voice if voice and known else self.eightx8_get_system_voice()

    @api.model
    def eightx8_apply_system_voice(self, content):
        return apply_say_voice(content, self.eightx8_get_system_voice())

    def eightx8_regenerate_webhook_token(self):
        self.ensure_one()
        self._eightx8_require_admin()
        self.sudo().with_context(skip_protected_fields=True).write({
            'eightx8_webhook_token': secrets.token_urlsafe(32)})
        if self.sudo().get_param('eightx8_auto_sync'):
            try:
                self.eightx8_register_webhooks()
            except Exception as e:
                self.connect_notify(
                    'Token changed, but the 8x8 webhooks were not updated: '
                    '{}'.format(e), title='8x8', warning=True, sticky=True)
        return True

    # -- HTTP --------------------------------------------------------------

    # The request helpers add the API key. Never expose them over RPC.
    @api.private
    @api.model
    def eightx8_api_request(self, method, url, payload=None, params=None,
                            timeout=20, raise_exc=True):
        """Perform one authenticated 8x8 API call and return the JSON body.

        The API key never appears in error messages or debug output. 8x8
        answers errors with HTTP 4xx/5xx and a ``statusCode``/``statusMessage``
        pair; the message is surfaced to the user.
        """
        api_key = self.sudo().get_param('eightx8_api_key')
        if not api_key:
            raise ValidationError('Set the 8x8 API key first!')
        try:
            response = requests.request(
                method.upper(), url,
                headers={
                    'Authorization': 'Bearer {}'.format(api_key),
                    'Accept': 'application/json',
                    'Content-Type': 'application/json',
                },
                json=payload, params=params, timeout=timeout)
        except requests.RequestException as exc:
            if not raise_exc:
                logger.warning('8x8 API request failed: %s', exc)
                return False
            raise ValidationError(
                '8x8 API request failed: {}'.format(exc)) from exc
        body = {}
        if response.content:
            try:
                body = response.json()
            except ValueError:
                body = {}
        if response.status_code >= 400:
            detail = ''
            if isinstance(body, dict):
                detail = body.get('statusMessage') or body.get('message') or ''
                code = body.get('statusCode')
                if code not in (None, '', response.status_code):
                    detail = '{} ({})'.format(detail, code) if detail else str(code)
            message = '8x8 API returned HTTP {}{}'.format(
                response.status_code, ': {}'.format(detail) if detail else '')
            if not raise_exc:
                logger.warning(message)
                return False
            raise ValidationError(message)
        return body

    @api.model
    def _eightx8_voice_url(self, path):
        base = (self.sudo().get_param('eightx8_voice_api_url')
                or EIGHTX8_VOICE_API_URL).rstrip('/')
        subaccount = self.sudo().get_param('eightx8_voice_subaccount_id')
        if not subaccount:
            raise ValidationError('Set the 8x8 voice subaccount ID first!')
        return '{}/api/v1/subaccounts/{}/{}'.format(
            base, subaccount, path.lstrip('/'))

    @api.private
    @api.model
    def eightx8_voice_request(self, method, path, payload=None, params=None,
                              timeout=20, raise_exc=True):
        return self.eightx8_api_request(
            method, self._eightx8_voice_url(path), payload=payload,
            params=params, timeout=timeout, raise_exc=raise_exc)

    @api.model
    def _eightx8_sms_url(self, path, account_level=False):
        base = (self.sudo().get_param('eightx8_sms_api_url')
                or EIGHTX8_SMS_API_URL).rstrip('/')
        if account_level:
            account = self.sudo().get_param('eightx8_account_id')
            if not account:
                raise ValidationError('Set the 8x8 account ID first!')
            return '{}/api/v1/accounts/{}/{}'.format(
                base, account, path.lstrip('/'))
        subaccount = self.sudo().get_param('eightx8_sms_subaccount_id')
        if not subaccount:
            raise ValidationError('Set the 8x8 SMS subaccount ID first!')
        return '{}/api/v1/subaccounts/{}/{}'.format(
            base, subaccount, path.lstrip('/'))

    @api.private
    @api.model
    def eightx8_sms_request(self, method, path, payload=None, params=None,
                            timeout=20, raise_exc=True, account_level=False):
        return self.eightx8_api_request(
            method, self._eightx8_sms_url(path, account_level=account_level),
            payload=payload, params=params, timeout=timeout,
            raise_exc=raise_exc)

    # -- account sync ------------------------------------------------------

    @api.private
    @api.model
    def eightx8_list_numbers(self):
        """Virtual numbers of the voice subaccount as plain dicts."""
        response = self.eightx8_voice_request('GET', 'numbers')
        items = response.get('numbers') if isinstance(response, dict) else None
        if not isinstance(items, list):
            # The sync removes the numbers missing here, with their routing.
            raise ValidationError('8x8 did not return the list of numbers.')
        numbers = []
        for item in items:
            msisdn = to_e164(item.get('msisdn'))
            if not msisdn:
                continue
            numbers.append({
                'number': msisdn,
                'sid': item.get('referenceId') or msisdn,
                'friendly_name': item.get('referenceId') or '',
                'status': item.get('operationalStatus') or '',
                'country': item.get('countryCode') or '',
            })
        return numbers

    def eightx8_sync(self):
        self._eightx8_require_admin()
        if not self.sudo().get_param('eightx8_api_key'):
            raise ValidationError('Set the 8x8 API key first!')
        if not self.sudo().get_param('eightx8_voice_subaccount_id'):
            raise ValidationError('Set the 8x8 voice subaccount ID first!')
        api_url_check = self.check_api_url()
        if api_url_check:
            raise ValidationError(api_url_check)
        self.env['connect.8x8.number'].sync()
        self.env['connect.8x8.outgoing_callerid'].sync()
        self.eightx8_sync_speech_profiles()
        self.eightx8_register_webhooks()
        self.connect_notify('8x8 account synchronized.', title='8x8')
        return True

    @api.private
    def eightx8_sync_speech_profiles(self):
        response = self.eightx8_voice_request(
            'GET', 'speech-profiles', raise_exc=False)
        if not response:
            return []
        profiles = [
            {
                'speechProfileCode': p.get('speechProfileCode'),
                'localeCode': p.get('localeCode'),
                'gender': p.get('gender'),
            }
            for p in response.get('speechProfiles') or []
            if p.get('speechProfileCode')
        ]
        self.sudo().set_param('eightx8_speech_profiles', json.dumps(profiles))
        return profiles

    @api.private
    def eightx8_register_webhooks(self):
        """Point the 8x8 webhooks at this Odoo (one URL per type).

        Voice webhooks live on the voice subaccount; SMS webhooks on the
        account, scoped to the SMS subaccount, and are only registered when
        the account id is known.
        """
        token = self.sudo().get_param('eightx8_webhook_token') or ''
        auth_header = 'Bearer {}'.format(token) if token else None
        status = []
        for webhook_type, endpoint in EIGHTX8_VOICE_WEBHOOKS:
            payload = {
                'type': webhook_type,
                'url': self.get_eightx8_webhook_url(endpoint),
                'httpAuthHeader': auth_header,
                'enabled': True,
            }
            self.eightx8_voice_request('POST', 'webhooks', payload=payload)
            status.append('{}: registered'.format(webhook_type))
            debug(self, '8x8 {} webhook registered.'.format(webhook_type))
        sms_subaccount = self.sudo().get_param('eightx8_sms_subaccount_id')
        account = self.sudo().get_param('eightx8_account_id')
        if sms_subaccount and account:
            payload = [
                {
                    'subAccountId': sms_subaccount,
                    'type': webhook_type,
                    'url': self.get_eightx8_webhook_url(endpoint),
                    'httpAuthorization': auth_header,
                    'enabled': True,
                }
                for webhook_type, endpoint in EIGHTX8_SMS_WEBHOOKS
            ]
            self.eightx8_sms_request(
                'POST', 'webhooks', payload=payload, account_level=True)
            status.append('SMS MO/DR: registered')
            debug(self, '8x8 SMS webhooks registered.')
        elif sms_subaccount:
            status.append(
                'SMS MO/DR: set the account ID or configure the URLs in the '
                '8x8 Connect portal')
        self.sudo().set_param(
            'eightx8_webhooks_status',
            '{} UTC\n{}'.format(fields.Datetime.now(), '\n'.join(status)))
        return True

    # -- click-to-call -----------------------------------------------------

    @api.model
    def eightx8_get_callerid(self, connect_user):
        """Caller ID for an outbound leg placed on behalf of a user."""
        number = connect_user.eightx8_outgoing_callerid
        if not number:
            number = self.env['connect.8x8.outgoing_callerid'].sudo().get_default()
        if not number:
            raise ValidationError(
                'Configure a default 8x8 outgoing caller ID first!')
        return number.number

    @api.model
    def eightx8_get_bridge_callerid(self, request):
        """Caller ID for the leg that connects an incoming call to a user."""
        mode = self.sudo().get_param('eightx8_bridge_callerid')
        request = request or {}
        caller = to_e164(request.get('source'))
        called = to_e164(request.get('destination'))
        # A later request can describe the leg to a user's phone. The first
        # leg knows who calls and which of our numbers was dialled.
        root = self.env['connect.channel']._eightx8_session_root(
            request.get('sessionId'))
        if root.technical_direction == 'inbound':
            caller = root.caller or caller
            called = root.called or called
        if mode == 'caller' and caller:
            return caller
        if called:
            return called
        default = self.env['connect.8x8.outgoing_callerid'].sudo().get_default()
        return default.number if default else caller

    @api.model
    def _eightx8_dial_number(self, number, partner):
        """E.164 for a dialled phone number. A national number needs the
        country of the contact or of the company."""
        if number.startswith('00'):
            number = '+' + number[2:]
        # This also drops an extension and the zero of +44 (0)20.
        number = format_number(self, number, partner._get_country())
        if number.startswith('0'):
            raise ValidationError(
                'Add the country code to the phone number, or set the '
                'country of the contact or of your company.')
        number = to_e164(number)
        if not number:
            raise ValidationError('Enter a phone number to call.')
        return number

    @api.model
    def originate_call(self, number, res_model=None, res_id=None, user=None, **kwargs):
        # Dispatch by the user's click-to-call provider; fall through to
        # other installed telephony modules when it is not 8x8.
        if self._get_originate_provider(user) != '8x8':
            return super().originate_call(
                number, res_model=res_model, res_id=res_id, user=user, **kwargs)
        dialed = re.sub(r'[\s().\-]', '', number) if isinstance(number, str) else ''
        if not dialed:
            raise ValidationError('Enter a phone number to call.')
        short = len(strip_number(dialed)) <= MAX_EXTEN_LEN
        if short:
            dialed = dialed.lstrip('+')
        # Extension 0100 is not extension 100, and extensions can be longer
        # than MAX_EXTEN_LEN.
        exten = self.env['connect.8x8.exten'].sudo().search(
            [('number', '=', dialed)], limit=1) if short or dialed.isdecimal() else None
        target = exten.dst if exten else None
        internal = short or bool(target and target._name == 'connect.user')
        if internal:
            # Internal call: resolve the extension to the user's phone.
            if not target or target._name != 'connect.user' or \
                    not target.active or not target.eightx8_phone_enabled or \
                    not target.eightx8_phone_number:
                raise ValidationError(
                    'Extension {} cannot be dialled from 8x8: only '
                    'extensions pointing at a user with an enabled 8x8 phone '
                    'can be called.'.format(dialed))
            number = to_e164(target.eightx8_phone_number)
        if not user:
            user = self.env.user
        connect_user = user.connect_user
        if not connect_user:
            raise ValidationError('User does not have a PBX user defined!')
        if not connect_user.eightx8_phone_number:
            raise ValidationError(
                'Set the 8x8 phone number on the Connect user first: 8x8 '
                'has no web phone, so click-to-call rings your phone and '
                'then connects the destination.')
        agent_phone = to_e164(connect_user.eightx8_phone_number)
        callerid = self.eightx8_get_callerid(connect_user)
        partner_id = False
        obj = self.env[res_model].browse(res_id) if res_model and res_id else False
        if res_model == 'res.partner' and obj:
            partner_id = res_id
        elif obj and hasattr(obj, 'partner_id') and obj.partner_id:
            partner_id = obj.partner_id.id
        elif obj and hasattr(obj, 'partner') and obj.partner:
            partner_id = obj.partner.id
        if not internal:
            number = self._eightx8_dial_number(
                dialed, self.env['res.partner'].browse(partner_id or []))
        # Two-leg callback: 8x8 dials the agent first; once answered the
        # second makeCall is bridged to it (max two makeCall per callflow).
        flow = Callflow()
        flow.make_call(callerid, agent_phone,
                       call_recording=connect_user.record_calls)
        flow.make_call(callerid, number)
        payload = flow.to_dict()
        payload['clientRequestId'] = 'odoo-c2c-{}-{}'.format(
            connect_user.id, fields.Datetime.now().strftime('%Y%m%d%H%M%S'))
        debug(self, 'Originate callflow: {}'.format(pretty_json(payload)))
        response = self.eightx8_voice_request(
            'POST', 'callflows', payload=payload) or {}
        session_id = response.get('sessionId')
        if not session_id or response.get('sessionStatus') != 'CREATED':
            raise ValidationError(
                '8x8 did not create the call: {}'.format(
                    response.get('statusMessage') or response))
        # The REST response carries no call-leg id: pre-create the agent
        # leg under the session id, the first call status webhook adopts
        # it (connect.channel._eightx8_adopt_session_channel).
        channel = self.env['connect.channel'].sudo().process_channel_event({
            'sid': session_id,
            'caller': callerid,
            'called': number,
            'to': agent_phone,
            'technical_direction': 'outbound-api',
            'status': 'initiated',
            'caller_pbx_user_id': connect_user.id,
        })
        channel.write({'eightx8_session_id': session_id})
        # Several contacts can share the number. Keep the one that was clicked.
        if partner_id and (res_model == 'res.partner' or not channel.partner):
            channel.partner = partner_id
        self.env['connect.call'].sudo().process_call_event(channel)
        if channel.call:
            channel.call.write({
                'eightx8_session_id': session_id,
                'eightx8_recording_pending': bool(connect_user.record_calls),
            })
        debug(self, 'Originate session {} created: {}'.format(
            session_id, format_eightx8_debug_payload(response)))
        return True

    def write(self, vals):
        if self.env.context.get('skip_protected_fields'):
            return super(Settings, self).write(vals)
        # A placeholder must not replace the secret it stands for.
        vals = {
            name: value for name, value in vals.items()
            if not (name in EIGHTX8_PROTECTED_FIELDS and value
                    and not value.strip('*'))}
        res = super(Settings, self).write(vals)
        changed_fields = {}
        for field_name in EIGHTX8_PROTECTED_FIELDS:
            if field_name in vals:
                # An emptied field removes the stored secret.
                value = vals[field_name] or False
                changed_fields.update({
                    field_name.replace('display_', '', 1): value,
                    field_name: '*' * len(value) if value else False,
                })
        if changed_fields:
            self.with_context(
                skip_protected_fields=True).sudo().write(changed_fields)
        if release.version_info[0] >= 17:
            self.env.registry.clear_cache()
        else:
            self.clear_caches()
        return res
