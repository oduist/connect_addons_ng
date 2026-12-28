# -*- coding: utf-8 -*-
import json
import logging
import re
from urllib.parse import urljoin

from odoo import fields, models, api
from odoo.exceptions import ValidationError

from vonage import Auth, HttpClientOptions, Vonage
from vonage_application import (
    ApplicationConfig,
    ApplicationUrl,
    Capabilities,
    MessagesWebhooks,
    Rtc,
    RtcWebhooks,
    VoiceUrl,
    VoiceWebhooks,
)
from vonage_application import Messages as MessagesCapability
from vonage_application import Voice as VoiceCapability
from vonage_jwt import JwtClient

from odoo.addons.connect.compat import check_access
from odoo.addons.connect.models.res_partner import format_number
from odoo.addons.connect.models.settings import debug


logger = logging.getLogger(__name__)

MAX_EXTEN_LEN = 4

VONAGE_PROTECTED_FIELDS = [
    'display_vonage_api_secret',
    'display_vonage_private_key',
    'display_vonage_signature_secret',
]

VONAGE_REGIONS = [
    ('na-east', 'North America East (Virginia)'),
    ('na-west', 'North America West (Oregon)'),
    ('eu-west', 'Europe West (Dublin)'),
    ('eu-east', 'Europe East (Frankfurt)'),
    ('apac-sng', 'Asia Pacific (Singapore)'),
    ('apac-australia', 'Asia Pacific (Sydney)'),
]


def format_connect_response(text):
    if not isinstance(text, str):
        text = str(text)
    symbol_pattern = re.compile(r"(\x08.)|\x08")
    text = symbol_pattern.sub("", text)
    color_pattern = re.compile(r"\x1b\[[\d;]+m")
    text = color_pattern.sub("", text)
    return text


def debug_json(data):
    """JSON for the debug log. Anyone can open a media link, so hide it."""
    def redact(value):
        if isinstance(value, dict):
            return {key: '[redacted]' if key in ('url', 'streamUrl') else redact(item)
                    for key, item in value.items()}
        return [redact(item) for item in value] if isinstance(value, list) else value
    return json.dumps(redact(data), indent=2)


def strip_number(number):
    """Strip number formatting"""
    if not isinstance(number, str):
        return number
    pattern = r"[\s\(\)\-\+]"
    return re.sub(pattern, "", number).lstrip("0")


def to_vonage_number(number):
    """Vonage APIs take bare E.164 digits without the leading +."""
    if not isinstance(number, str):
        return number
    return re.sub(r'[^\d]', '', number)


def to_e164(number):
    """Normalize a webhook-supplied number to +E.164 for storage.

    Short strings (extensions, client user names) are returned as is.
    """
    if not isinstance(number, str):
        return number
    if re.match(r'^\d+$', number) and len(number) > MAX_EXTEN_LEN:
        return '+{}'.format(number)
    return number


def is_vonage_caller_number(digits):
    """Vonage takes only a full phone number in the `from` field."""
    return bool(re.match(r'^[1-9]\d{6,14}$', digits or ''))


def lock_vonage_event(cr, key):
    """Hold the lock of the webhook controller until the transaction ends.

    Events about a resource just created through the API can arrive before
    its record is committed. They wait and then find it.
    """
    cr.execute(
        'SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))',
        ('connect_vonage.webhook', str(key)))


def lock_vonage_webhook(cr, resource, identifier):
    """Serialize webhook retries for one provider resource UUID."""
    cr.execute(
        'SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))',
        ('connect_vonage.{}:{}'.format(resource, identifier),),
    )


class Settings(models.Model):
    _inherit = 'connect.settings'

    vonage_api_key = fields.Char(string='Vonage API Key')
    # Never grant the secrets below to connect.group_webhook: the webhook
    # user is the identity of all public webhook controllers, and
    # get_param() returns groups-restricted fields to group members.
    # Signature validation in the controllers reads secrets via sudo().
    vonage_api_secret = fields.Char(groups="base.group_erp_manager")
    display_vonage_api_secret = fields.Char()
    vonage_application_id = fields.Char(string='Vonage Application ID')
    vonage_private_key = fields.Text(groups="base.group_erp_manager")
    display_vonage_private_key = fields.Text()
    vonage_signature_secret = fields.Char(groups="base.group_erp_manager")
    display_vonage_signature_secret = fields.Char()
    vonage_region = fields.Selection(
        selection=VONAGE_REGIONS, string='Vonage Region')
    vonage_balance = fields.Char(readonly=True)
    vonage_auto_sync = fields.Boolean(default=True)
    vonage_verify_requests = fields.Boolean(
        default=True, string='Verify Vonage Requests')

    @api.private
    @api.model
    def vonage_get_client(self):
        # connect.settings is admin-only; credentials are read with sudo()
        # below, so no caller-level model access check is needed here.
        api_key = self.sudo().get_param('vonage_api_key')
        api_secret = self.sudo().get_param('vonage_api_secret')
        application_id = self.sudo().get_param('vonage_application_id')
        private_key = self.sudo().get_param('vonage_private_key')
        auth_kwargs = {}
        if api_key and api_secret:
            auth_kwargs.update({'api_key': api_key, 'api_secret': api_secret})
        if application_id and private_key:
            auth_kwargs.update({
                'application_id': application_id,
                'private_key': private_key,
            })
        if not auth_kwargs:
            raise ValidationError('Set Vonage API keys first!')
        try:
            return Vonage(Auth(**auth_kwargs), HttpClientOptions())
        except Exception as e:
            raise ValidationError(format_connect_response(e))

    @api.private
    @api.model
    def vonage_get_jwt_client(self):
        """JWT factory for the web phone tokens (RS256, application key)."""
        application_id = self.sudo().get_param('vonage_application_id')
        private_key = self.sudo().get_param('vonage_private_key')
        if not (application_id and private_key):
            raise ValidationError(
                'Vonage application is not configured! Run Vonage sync first.')
        return JwtClient(application_id, private_key)

    @api.model
    def get_vonage_webhook_url(self, path):
        api_url = self.sudo().get_param('api_url')
        return urljoin(api_url, 'vonage/webhook/{}'.format(path))

    def _get_application_config(self):
        voice_capability = VoiceCapability(
            webhooks=VoiceWebhooks(
                answer_url=VoiceUrl(
                    address=self.get_vonage_webhook_url('answer'),
                    http_method='POST',
                ),
                event_url=VoiceUrl(
                    address=self.get_vonage_webhook_url('event'),
                    http_method='POST',
                ),
            ),
            signed_callbacks=True,
        )
        region = self.sudo().get_param('vonage_region')
        if region:
            voice_capability.region = region
        return ApplicationConfig(
            name='Odoo Connect',
            capabilities=Capabilities(
                voice=voice_capability,
                messages=MessagesCapability(
                    webhooks=MessagesWebhooks(
                        inbound_url=ApplicationUrl(
                            address=self.get_vonage_webhook_url('message'),
                            http_method='POST',
                        ),
                        status_url=ApplicationUrl(
                            address=self.get_vonage_webhook_url(
                                'message_status'),
                            http_method='POST',
                        ),
                    ),
                    version='v1',
                ),
                rtc=Rtc(
                    webhooks=RtcWebhooks(
                        event_url=ApplicationUrl(
                            address=self.get_vonage_webhook_url('rtc'),
                            http_method='POST',
                        ),
                    ),
                    signed_callbacks=True,
                ),
            ),
        )

    def sync_vonage_application(self):
        """Create the Vonage Application or re-point its webhook URLs.

        The private key is returned by Vonage only on creation, so it is
        stored immediately in the protected settings fields.
        """
        # Credentials are read with sudo(), so check the caller over RPC.
        check_access(self, 'write')
        client = self.vonage_get_client()
        config = self._get_application_config()
        application_id = self.sudo().get_param('vonage_application_id')
        if application_id:
            # The update replaces the whole application. Keep what Odoo does
            # not manage on an application reused from the Vonage account.
            existing = client.application.get_application(application_id)
            config.name = existing.name
            config.privacy = existing.privacy
            if existing.capabilities:
                config.capabilities.vbc = existing.capabilities.vbc
                config.capabilities.verify = existing.capabilities.verify
                if config.capabilities.verify:
                    # Vonage does not accept the version in an update.
                    config.capabilities.verify.version = None
            client.application.update_application(application_id, config)
            debug(self, 'Vonage application {} updated.'.format(
                application_id))
        else:
            app_data = client.application.create_application(config)
            private_key = getattr(app_data.keys, 'private_key', None)
            settings = self.sudo().with_context(skip_protected_fields=True)
            settings.set_param('vonage_application_id', app_data.id)
            if private_key:
                settings.set_param('vonage_private_key', private_key)
                settings.set_param(
                    'display_vonage_private_key', '*' * 16)
            debug(self, 'Vonage application {} created.'.format(app_data.id))
        return True

    def sync_vonage(self):
        check_access(self, 'write')
        if not (
            self.sudo().get_param('vonage_api_key')
            and self.sudo().get_param('vonage_api_secret')
        ):
            raise ValidationError('You must set Vonage API key and secret!')
        api_url_check = self.check_api_url()
        if api_url_check:
            raise ValidationError(api_url_check)
        try:
            self.sync_vonage_application()
            # The application private key is returned only once. Keep it
            # even if a subsequent resource sync needs to be retried.
            try:
                with self.env.cr.savepoint():
                    self.env['connect.user'].sync_vonage_users()
                    self.env['connect.vonage.number'].sync()
                    self.env['connect.vonage.outgoing_callerid'].sync()
            except Exception:
                logger.exception('Vonage resource synchronization failed')
                return {
                    'type': 'ir.actions.client', 'tag': 'display_notification',
                    'params': {
                        'title': 'Vonage sync incomplete',
                        'message': 'Application saved. Check the server log and retry synchronization.',
                        'type': 'warning', 'sticky': True,
                    },
                }
            self.connect_notify(
                'Vonage account synced successfully', title='Sync Complete')
        except ValidationError:
            raise
        except Exception as e:
            if 'Authentication failed' in str(e) or '401' in str(e):
                raise ValidationError(
                    'Error authenticating requests to the Vonage API! '
                    'Check your API key and secret!')
            raise ValidationError(format_connect_response(e))

    def get_vonage_balance(self):
        check_access(self, 'write')
        try:
            client = self.vonage_get_client()
            balance = client.account.get_balance()
            value = '{:.2f} EUR'.format(float(balance.value))
            self.set_param('vonage_balance', value)
            self.connect_notify(
                'Vonage Balance: {}'.format(value), title='Balance Update')
            return value
        except Exception as e:
            error_msg = 'Failed to fetch Vonage balance: {}'.format(
                format_connect_response(e))
            self.connect_notify(error_msg, title='Balance Error', warning=True)
            raise ValidationError(error_msg)

    @api.private
    @api.model
    def vonage_create_call(self, payload):
        """POST /v1/calls with a raw payload.

        The SDK's CreateCallRequest does not model `app` endpoints in its
        `to` field, so calls to a Client SDK user are placed through the
        HTTP client directly (JWT auth, JSON body).
        """
        client = self.vonage_get_client()
        http_client = client.voice.http_client
        return http_client.post(http_client.api_host, '/v1/calls', payload)

    @api.model
    def _vonage_call_limit(self):
        # Vonage accepts up to 7200 seconds.
        limit = self.sudo().get_param('call_duration_limit') or 0
        return min(limit, 7200) if limit > 0 else 7200

    @api.model
    def _vonage_dial_number(self, number, partner):
        """E.164 for a phone number. A national number needs the country of
        the contact or of the company."""
        if number.startswith('00'):
            number = '+' + number[2:]
        # This also drops the zero of +44 (0)20.
        number = format_number(self, number, partner._get_country())
        if number.startswith('0'):
            raise ValidationError(
                'Add the country code to the phone number, or set the '
                'country of the contact or of your company.')
        return to_e164(number)

    @api.model
    def originate_call(self, number, res_model=None, res_id=None, user=None,
                       whatsapp_call=False, **kwargs):
        if self._get_originate_provider(user) != 'vonage':
            return super().originate_call(
                number, res_model=res_model, res_id=res_id, user=user,
                whatsapp_call=whatsapp_call, **kwargs)
        if whatsapp_call:
            raise ValidationError(
                'WhatsApp calls are not supported by the Vonage module!')
        dialed = re.sub(r'[\s().\-]', '', number) if isinstance(number, str) else ''
        short = len(strip_number(dialed)) <= MAX_EXTEN_LEN
        if short:
            dialed = dialed.lstrip('+')
        # Extension 0100 is not extension 100, and extensions can be longer
        # than MAX_EXTEN_LEN.
        exten = self.env['connect.vonage.exten']
        if short or dialed.isdecimal():
            exten = exten.search([('number', '=', dialed)], limit=1)
        # An extension can consist of zeros only. A phone number cannot.
        if not exten and not strip_number(dialed):
            raise ValidationError('Enter a phone number to call.')
        partner_id = False
        obj = self.env[res_model].browse(res_id) if res_model and res_id else False
        if res_model == 'res.partner' and obj:
            partner_id = res_id
        elif obj and hasattr(obj, 'partner_id') and obj.partner_id:
            partner_id = obj.partner_id.id
        elif obj and hasattr(obj, 'partner') and obj.partner:
            partner_id = obj.partner.id
        if exten:
            number = exten.number
        elif short:
            number = strip_number(dialed)
        else:
            number = self._vonage_dial_number(
                dialed, self.env['res.partner'].browse(partner_id or []))
        if not exten:
            digits = to_vonage_number(number)
            if (dialed[:1] in ('*', '#') or re.search(r'[*#]|.\+', number)
                    or not 0 < len(digits) <= 15):
                # Without its * and # a service code is somebody's phone
                # number, and so are the joined digits of two numbers.
                raise ValidationError('Enter a phone number to call.')
            # Drop a label, as in "+44 20 7946 0958 (mobile)".
            number = ('+' if number.startswith('+') else '') + digits
        if not user:
            user = self.env.user
        if not user.connect_user:
            raise ValidationError('User does not have a PBX user defined!')
        if not user.connect_user.vonage_username:
            raise ValidationError('User does not have a Vonage username defined!')
        api_url = self.sudo().get_param('api_url')
        event_url = urljoin(api_url, 'vonage/webhook/event')
        callerid = user.connect_user.vonage_outgoing_callerid
        if not callerid:
            callerid = self.env['connect.vonage.outgoing_callerid'].search(
                [('is_default', '=', True)], limit=1)
        callerId = callerid.number
        if not callerId:
            raise ValidationError(
                'You must configure a default number for caller ID!')
        if exten:
            ncco = exten.sudo().render()
        else:
            ncco = []
            if user.connect_user.record_calls:
                ncco.append({
                    'action': 'record',
                    'format': 'mp3',
                    'split': 'conversation',
                    'eventUrl': [self.get_vonage_webhook_url('recording')],
                    'eventMethod': 'POST',
                })
            ncco.append({
                'action': 'connect',
                'endpoint': [{
                    'type': 'phone',
                    'number': to_vonage_number(number),
                }],
                'from': to_vonage_number(callerId),
                'limit': self._vonage_call_limit(),
                'eventUrl': [event_url],
                'eventMethod': 'POST',
            })
        payload = {
            'to': [{'type': 'app', 'user': user.connect_user.vonage_username}],
            'from': {
                'type': 'phone',
                'number': to_vonage_number(callerId or number),
            },
            'ncco': ncco,
            'event_url': [event_url],
            'event_method': 'POST',
        }
        debug(self, 'Originate NCCO: {}'.format(debug_json(ncco)))
        try:
            response = self.vonage_create_call(payload)
        except ValidationError:
            raise
        except Exception as e:
            logger.exception('Vonage call error:')
            raise ValidationError(format_connect_response(e))
        lock_vonage_event(
            self.env.cr, response.get('conversation_uuid') or response['uuid'])
        self.env['connect.channel'].sudo().create({
            'sid': response['uuid'],
            'conversation_uuid': response.get('conversation_uuid'),
            'technical_direction': 'outbound-api',
            'caller_user': user.id,
            'caller_pbx_user': user.connect_user.id,
            'partner': partner_id,
            'called': number,
            'caller': callerId,
        })

    @api.model
    def _drop_masked_secrets(self, vals):
        # A placeholder must not replace the secret it stands for.
        return {
            name: value for name, value in super()._drop_masked_secrets(vals).items()
            if not (name in VONAGE_PROTECTED_FIELDS and value
                    and not value.strip('*'))
        }

    def _store_protected_fields(self, vals):
        super()._store_protected_fields(vals)
        changed_fields = {}
        for field_name in VONAGE_PROTECTED_FIELDS:
            if field_name in vals:
                # An emptied field removes the stored secret.
                value = (vals[field_name] or '').strip() or False
                changed_fields[field_name.replace('display_', '', 1)] = value
                changed_fields[field_name] = '*' * len(value) if value else False
        if changed_fields:
            # The caller was authorized on the display fields. Only the
            # matching secrets need elevated access.
            self.with_context(
                skip_protected_fields=True).sudo().write(changed_fields)
