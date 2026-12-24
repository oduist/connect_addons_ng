"""Compare and publish exactly one selected account route."""

from urllib.parse import urlsplit

from odoo import fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .catalog import ADMIN, check_review, review_values
from .sms_region import KINDS as SMS_REGIONS, REGIONS, SmsRegion
from .twilio_api import (
    JsonPayload, account_sid, callback_url, message_fallback, messaging_client, request, require_admin,
    revision, sms_client, valid_sid, verified_callbacks,
)
from .whatsapp import is_phone

ROUTES = [
    ('voice', 'Phone number · voice callbacks'),
    ('sms', 'Phone number · SMS callbacks'),
    ('number_region', 'Phone number · inbound voice region'),
    ('sms_number_region', 'Phone number · SMS processing region'),
    ('sms_short_region', 'Short code · SMS processing region'),
    ('sender', 'WhatsApp · messaging callbacks'),
    ('application', 'WhatsApp · voice application'),
    ('domain', 'SIP domain · voice callbacks'),
    ('domain_region', 'SIP domain · inbound voice region'),
]


def shown(key, value):
    """Previous destinations may carry credentials, signed paths or queries."""
    if not value:
        return '—'
    if key.endswith(('_url', '_callback')):
        try:
            return urlsplit(value).hostname or '(URL set)'
        except ValueError:
            return '(invalid URL)'
    return str(value)


class RouteChange:
    def __init__(self, settings):
        self.settings = settings
        self.env = settings.env
        self.account = account_sid(self.env)
        self.kind = settings.twilio_route_kind
        self.fallback = (message_fallback(self.env) if self.kind == 'sms'
                         else settings.get_param('api_fallback_url'))
        self.wanted = {}
        self.current = {}
        self.target = None
        self.sdk = None
        self.identity = None

    def _check(self, row):
        if not row or row.sid != self.target.sid:
            raise ValidationError('Twilio returned an unexpected resource.')
        if self.kind in ('sender', 'application'):
            if row.sender_id != 'whatsapp:' + self.identity:
                raise ValidationError('Twilio returned another WhatsApp sender.')
        elif (row.account_sid != self.account or (row.domain_name if self.kind.startswith('domain')
                                                  else row.phone_number) != self.identity):
            raise ValidationError('Twilio returned another account or destination.')

    def _region(self, domain):
        self.sdk = (self.client.routes.v2.sip_domains(self.identity) if domain
                    else self.client.routes.v2.phone_numbers(self.identity))
        result = request('inbound region', self.sdk.fetch, allow_missing=not domain)
        if result is None:
            # A number with no explicit route uses US1 (Twilio 20404).
            self.current = {'voice_region': 'us1'}
        else:
            self._check_region(result, domain)
            self.current = {'voice_region': result.voice_region}
        self.wanted = {'voice_region': self.settings.twilio_region}

    def _check_region(self, row, domain):
        if (row.account_sid != self.account or (row.sip_domain if domain else row.phone_number) != self.identity
                or not row.voice_region):
            raise ValidationError('Twilio returned an unexpected regional route.')

    def _voice(self, row, path, domain=False):
        status = 'voice_status_callback_url' if domain else 'status_callback'
        method = 'voice_status_callback_method' if domain else 'status_callback_method'
        self.wanted = {'voice_url': callback_url(self.env, path), 'voice_method': 'POST',
                       status: callback_url(self.env, 'callstatus'), method: 'POST'}
        if self.fallback:
            self.wanted.update(voice_fallback_url=callback_url(self.env, path, base=self.fallback),
                               voice_fallback_method='POST')
        self.current = {key: getattr(row, key, None) for key in self.wanted}

    def _number(self):
        self.target = self.settings.twilio_route_number
        number = self.target
        if not number or number.is_ignored or not is_phone(number.phone_number) or not valid_sid(number.sid, 'PN'):
            raise ValidationError('Select a synchronized, non-ignored phone number.')
        if number.twilio_account_sid and number.twilio_account_sid != self.account:
            raise ValidationError('Select a number from the active account.')
        self.identity = number.phone_number
        if self.kind == 'sms' and self.settings.twilio_region == 'ie1' and self.identity.startswith('+1'):
            raise ValidationError('SMS to or from +1 numbers is unavailable in IE1.')
        self.sdk = self.client.incoming_phone_numbers(number.sid)
        row = request('number routing', self.sdk.fetch)
        self._check(row)
        if not isinstance(row.capabilities, dict):
            raise ValidationError('Twilio did not confirm the phone number capabilities.')
        capabilities = {key.lower(): value is True for key, value in row.capabilities.items()}
        if self.kind == 'sms':
            if row.sms_application_sid or not capabilities.get('sms'):
                raise ValidationError('Use an SMS-capable number without an assigned SMS application.')
            self.wanted = {'sms_url': callback_url(self.env, 'message'), 'sms_method': 'POST'}
            if self.fallback:
                self.wanted.update(sms_fallback_url=callback_url(self.env, 'message', base=self.fallback),
                                   sms_fallback_method='POST')
            elif row.sms_fallback_url:
                raise ValidationError('Review the existing SMS fallback at %s. Configure the Twilio messaging '
                                      'fallback or remove the old one in Twilio before publishing.'
                                      % shown('sms_fallback_url', row.sms_fallback_url))
            self.current = {key: getattr(row, key, None) for key in self.wanted}
        else:
            if row.trunk_sid or row.voice_application_sid or not capabilities.get('voice'):
                raise ValidationError('Check voice capability and existing trunk or voice application ownership.')
            if self.kind == 'voice':
                self._voice(row, 'number')
            else:
                self._region(False)

    def _domain(self):
        self.target = self.settings.twilio_route_domain
        domain = self.target
        if not domain or not valid_sid(domain.sid, 'SD') or (
                domain.twilio_account_sid and domain.twilio_account_sid != self.account):
            raise ValidationError('Select an existing SIP domain in this account.')
        self.identity = domain.domain_name
        self.sdk = self.client.sip.domains(domain.sid)
        row = request('SIP domain routing', self.sdk.fetch)
        self._check(row)
        if row.byoc_trunk_sid:
            raise ValidationError('Keep the assigned BYOC trunk configuration.')
        if self.kind == 'domain_region':
            self._region(True)
        else:
            app = domain.application
            app._check_binding()
            if app.twilio_linked:
                raise ValidationError('Publish the local TwiML application before using it on a domain.')
            self._voice(row, 'twiml/%s' % app.id, domain=True)

    def _sender(self):
        self.target = self.settings.twilio_route_sender
        sender = self.target
        if (not sender or sender.no_sync or not valid_sid(sender.sid, 'XE') or not is_phone(sender.number)
                or sender.twilio_account_sid and sender.twilio_account_sid != self.account):
            raise ValidationError('Select a synchronized WhatsApp sender from this account.')
        self.identity = sender.number
        client = messaging_client(self.settings)
        if client.username != self.account:
            raise ValidationError('Use the account Auth Token to confirm WhatsApp sender ownership.')
        self.sdk = client.messaging.v2.channels_senders(sender.sid)
        row = request('WhatsApp sender', self.sdk.fetch)
        self._check(row)
        if self.kind == 'application':
            app = sender.voice_application
            if not app:
                raise ValidationError('Select a voice application on the sender.')
            app._check_binding()
            app._fetch_application(self.client, app.sid)
            self.wanted = {'voice_application_sid': app.sid}
            original = row.configuration or {}
        else:
            original = row.webhook or {}
            self.wanted = {'callback_url': callback_url(self.env, 'message'), 'callback_method': 'POST',
                           'status_callback_url': callback_url(self.env, 'message_status'),
                           'status_callback_method': 'POST'}
        if not isinstance(original, dict):
            raise UserError('Unrecognized WhatsApp configuration. Verify the sender in Twilio.')
        self.current = {key: original.get(key) for key in self.wanted}

    def compare(self):
        self.client = sms_client(self.settings) if self.kind == 'sms' else self.settings.get_client()
        if self.kind in ('voice', 'sms', 'number_region'):
            self._number()
        elif self.kind in ('domain', 'domain_region'):
            self._domain()
        elif self.kind in ('sender', 'application'):
            self._sender()
        else:
            raise ValidationError('Select the route to compare.')
        lines = [dict(ROUTES)[self.kind] + ' · ' + self.identity]
        for key, value in self.wanted.items():
            if self.current[key] != value:
                label = key.replace('_', ' ').capitalize().replace(' url', ' URL').replace(' sid', ' SID')
                lines.append('%s   %s → %s' % (label, shown(key, self.current[key]), value))
        if len(lines) == 1:
            return False, lines[0] + '\nNo changes.'
        digest = revision(self.account, self.kind, self.settings.twilio_region, self.settings.twilio_edge,
                          self.target.id, self.target.sid, self.identity, self.current, self.wanted)
        return digest, '\n'.join(lines)

    def publish(self):
        if self.kind in ('sender', 'application'):
            key = 'webhook' if self.kind == 'sender' else 'configuration'
            args = {'messaging_v2_channels_sender_requests_update': JsonPayload({key: self.wanted})}
        else:
            args = self.wanted
        result = request('updating the selected route', self.sdk.update, **args)
        if self.kind.endswith('_region'):
            self._check_region(result, self.kind == 'domain_region')
            if result.voice_region != self.wanted['voice_region']:
                raise UserError('Twilio did not confirm the requested region. Compare again before retrying.')
        else:
            self._check(result)


class RoutingSettings(models.Model):
    _inherit = 'connect.settings'

    twilio_allow_routing = fields.Boolean('Allow routing changes in Twilio', groups=ADMIN)
    twilio_route_kind = fields.Selection(ROUTES, string='Change', groups=ADMIN, default='voice')
    twilio_route_number = fields.Many2one('connect.twilio.number', 'Phone number', groups=ADMIN)
    twilio_route_sender = fields.Many2one('connect.whatsapp_sender', 'WhatsApp sender', groups=ADMIN)
    twilio_route_domain = fields.Many2one('connect.twilio.domain', 'SIP domain', groups=ADMIN)
    twilio_route_short_sid = fields.Char('Short code SID', groups=ADMIN, copy=False)
    twilio_route_short_country = fields.Many2one('res.country', 'Short code country', groups=ADMIN, copy=False)
    twilio_route_sms_target = fields.Selection(REGIONS, string='Target SMS region', groups=ADMIN, copy=False)
    twilio_route_sms_step = fields.Selection([('webhook', 'Prepare target webhook'), ('region', 'Move SMS traffic')],
                                              string='SMS change', groups=ADMIN, default='webhook', copy=False)
    twilio_route_checked = fields.Datetime('Route checked at', groups=ADMIN, readonly=True)
    twilio_route_reviewer = fields.Many2one('res.users', 'Route reviewed by', groups=ADMIN, readonly=True)
    twilio_route_revision = fields.Char(groups=ADMIN, readonly=True)
    twilio_route_preview = fields.Text('Routing changes', groups=ADMIN, readonly=True)

    def write(self, vals):
        if set(vals).intersection({'twilio_route_' + key for key in ('preview', 'revision', 'checked', 'reviewer')}):
            raise AccessError('Use Compare route to refresh the routing review.')
        if {'twilio_route_kind', 'twilio_route_number', 'twilio_route_sender', 'twilio_route_domain',
                'twilio_route_short_sid', 'twilio_route_short_country', 'twilio_route_sms_target',
                'twilio_route_sms_step', 'twilio_message_fallback_url', 'twilio_sms_ie_key', 'twilio_sms_ie_secret', 'display_twilio_sms_ie_secret',
                'account_sid', 'auth_token', 'display_auth_token', 'twilio_region', 'twilio_edge'}.intersection(vals):
            vals = dict(vals, **review_values(self, 'twilio_route', False, False))
        return super().write(vals)

    def _twilio_route_change(self):
        return SmsRegion(self) if self.twilio_route_kind in SMS_REGIONS else RouteChange(self)

    def action_twilio_compare_route(self):
        self.ensure_one()
        require_admin(self)
        digest, report = self._twilio_route_change().compare()
        super().write(review_values(self, 'twilio_route', digest, report))
        return True

    def action_twilio_publish_route(self):
        check_review(self, 'twilio_route')
        if not self.twilio_allow_routing:
            raise UserError('Enable routing changes before publishing.')
        verified_callbacks(self.env)
        change = self._twilio_route_change()
        digest, report = change.compare()
        if not digest or digest != self.twilio_route_revision:
            raise UserError('The selected route changed. Compare again before publishing.')
        change.publish()
        super().write(review_values(self, 'twilio_route', False,
                                    'Submitted to Twilio. Compare again to verify.\n' + report))
        return True
