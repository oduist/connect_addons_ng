"""Opt-in Twilio Compliance Signals checks. Never infer consent from a window."""

import re
from datetime import datetime

import phonenumbers
from odoo import fields, models
from odoo.exceptions import UserError, ValidationError

from .catalog import ADMIN
from .messaging_consent import CONSENT
from .service_delivery import DeliveryBlocked
from .twilio_api import JsonPayload, messaging_client, reload_form, request, require_admin, require_us1

USES = [(v, v.capitalize()) for v in ('OTP', 'NOTIFICATIONS', 'FRAUD', 'SECURITY', 'CUSTOMERCARE', 'DELIVERY',
                                     'EDUCATION', 'EVENTS', 'POLLING', 'ANNOUNCEMENTS', 'MARKETING')]
CHANNELS = [('SMS', 'SMS'), ('MMS', 'MMS'), ('RCS', 'RCS'), ('CALL', 'Call')]
ACTIVE = ('STATE_QUIET_HOURS', 'FEDERAL_QUIET_HOURS')
INACTIVE = ('OUTSIDE_QUIET_HOURS', 'EXEMPT_USE_CASE')
UNKNOWN = 'Twilio could not verify US quiet hours. Review the recipient and settings before sending.'


def country(number):
    try:
        return phonenumbers.region_code_for_number(phonenumbers.parse(number)) if number.startswith('+1') else None
    except phonenumbers.NumberParseException:
        return None


def check(settings, number, channel, use, *, body=None, postal=None, when=None):
    require_us1(settings.env, 'Compliance Signals')
    if country(number) != 'US' or channel not in dict(CHANNELS):
        raise ValidationError('Select a US recipient and a supported channel.')
    data = JsonPayload(signals=['QUIET_HOURS'], to=number, channel=channel, countryIsoCode='US')
    if use in dict(USES):
        data['useCase'] = use
    elif use == 'body' and isinstance(body, str) and body.strip() and len(body) <= 1600:
        data['body'] = body
    else:
        raise ValidationError('Select a message intent or supply up to 1,600 characters for classification.')
    if postal:
        if not re.fullmatch(r'[0-9]{5}(?:-[0-9]{4})?', postal):
            raise ValidationError('Check the US ZIP code.')
        data['zipCode'] = postal
    if when:
        if when <= fields.Datetime.now():
            raise ValidationError('Select a future time for quiet hours evaluation.')
        data['sendAt'] = when.isoformat() + 'Z'
    api = messaging_client(settings).accounts.v1
    row = request('quiet hours', api.compliance_signals_check.create, create_compliance_signals_check_request=data)
    answer = row.signals.get('quietHours') if isinstance(row.signals, dict) else None
    if not isinstance(answer, dict) or type(answer.get('isActive')) is not bool:
        raise UserError(UNKNOWN)
    active, reason = answer['isActive'], answer.get('reason')
    if reason not in (ACTIVE if active else INACTIVE):
        raise UserError(UNKNOWN)
    text = ('Quiet hours apply' if active else 'Outside quiet hours or exempt') + ' · ' + reason
    window = answer.get('sendingWindow')
    if window is not None:
        try:
            start, end = [datetime.fromisoformat(window[key].replace('Z', '+00:00')) for key in ('startAt', 'endAt')]
            if not start.tzinfo or not end.tzinfo or start >= end:
                raise ValueError()
        except (ValueError, KeyError, TypeError, AttributeError):
            raise UserError(UNKNOWN) from None
        text += '\nSending window from %s to %s' % (start.isoformat(), end.isoformat())
    return active, text


class QuietHoursSettings(models.Model):
    _inherit = 'connect.settings'

    twilio_quiet_rule = fields.Selection([('off', 'No automatic check'), ('body', 'Classify each message body')] + USES,
        string='US quiet hours', groups=ADMIN, default='off',
        help='Enable only with access to Compliance Signals. An intent applies to all US sends. '
             'Classification sends the text to Twilio and cannot classify a template or file without text.')

    def _check_quiet_hours(self, payload, channel):
        rule = self.get_param('twilio_quiet_rule')
        number = payload['to']
        if not rule or rule == 'off' or channel == 'WhatsApp' or not number.startswith('+1'):
            return
        destination = country(number)
        if not destination:
            raise DeliveryBlocked(UNKNOWN)
        if destination != 'US':
            return
        try:
            active, _text = check(self, number, channel.upper(), rule,
                                  body=payload.get('body'), when=payload.get('send_at'))
        except UserError:
            raise DeliveryBlocked(UNKNOWN) from None
        if active:
            raise DeliveryBlocked('US quiet hours apply. Choose a different send time.')
        # A STOP can arrive during the external check.
        self.env[CONSENT].sudo().with_context({})._require(self.get_param('account_sid'), payload,
                                                            staged=bool(payload.get('media_url')))


class ConsentQuietHours(models.Model):
    _inherit = CONSENT

    quiet_channel = fields.Selection(CHANNELS, 'Channel', default='SMS')
    quiet_use = fields.Selection(USES, 'Use case')
    quiet_at = fields.Datetime('Send time')
    quiet_result = fields.Text('Quiet hours check', readonly=True)
    quiet_checked = fields.Datetime('Checked at', readonly=True)

    def action_check_quiet_hours(self):
        require_admin(self)
        self.ensure_one()
        self._active_account()
        if self.country_code and self.country_code != 'US':
            raise ValidationError('Select a US contact for Compliance Signals.')
        _active, text = check(self.env['connect.settings'], self.recipient, self.quiet_channel, self.quiet_use,
                              postal=self.zip_code, when=self.quiet_at)
        self._save({'quiet_result': text, 'quiet_checked': fields.Datetime.now()})
        return reload_form()
