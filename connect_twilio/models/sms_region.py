"""Review a regional SMS webhook or processing region without changing Voice."""

from odoo.addons.connect import compat
import re
from urllib.parse import urlsplit

from odoo.exceptions import UserError, ValidationError
from twilio.rest.routes.v3.iso_country_code import IsoCountryCodeList

from .twilio_api import (
    account_sid, callback_url, message_fallback, messaging_client, paid_request, request, require_us1, revision, valid_sid,
)
from .whatsapp import is_phone

KINDS = ('sms_number_region', 'sms_short_region')
REGIONS = [('us1', 'US1'), ('ie1', 'IE1')]


class SmsRegion:
    """Routes V3 is served by US1. Sender configuration is regional."""

    def __init__(self, settings):
        self.settings = settings
        self.env = settings.env
        self.account = account_sid(self.env)
        self.short = settings.twilio_route_kind == 'sms_short_region'
        self.step = settings.twilio_route_sms_step
        self.target = settings.twilio_route_sms_target
        self.address = self.country = self.sid = self.voice = None

    def _sender(self, client):
        return client.short_codes(self.sid) if self.short else client.incoming_phone_numbers(self.sid)

    def _verify_sender(self, row):
        if row.account_sid != self.account or row.sid != self.sid:
            raise ValidationError('The regional sender does not belong to this Twilio account.')
        if self.short:
            if (not re.fullmatch(r'[0-9]{2,10}', row.short_code or '')
                    or self.address and row.short_code != self.address):
                raise ValidationError('The short code does not match the selected sender.')
            self.address = row.short_code
        else:
            if row.phone_number != self.address:
                raise ValidationError('The phone number changed. Refresh the number before comparing.')
            sms = isinstance(row.capabilities, dict) and any(
                k.lower() == 'sms' and v is True for k, v in row.capabilities.items())
            if not sms or row.sms_application_sid:
                raise ValidationError('Use an SMS-capable number without an assigned SMS application.')

    def _verify_region(self, row):
        # The documented V3 examples omit accountSid. US1 account authentication
        # and a separate SID-bound account read establish ownership in that case.
        if (row.account_sid and row.account_sid != self.account
                or self.short and (row.short_code != self.address or row.iso_country_code != self.country)
                or not self.short and row.phone_number != self.address):
            raise UserError('Twilio returned another account, sender or country.')
        if row.messaging_region not in dict(REGIONS):
            raise UserError('Twilio did not confirm the sender’s current SMS region.')
        if not self.short and row.voice_region not in ('us1', 'ie1', 'au1'):
            raise UserError('Twilio did not confirm the current Voice region.')

    def _identify(self, us):
        if self.short:
            self.sid = (self.settings.twilio_route_short_sid or '').strip()
            self.country = self.settings.twilio_route_short_country.code
            if not valid_sid(self.sid, 'SC') or not re.fullmatch('[A-Z]{2}', self.country or ''):
                raise ValidationError('Select the short code country and enter an SC SID.')
        else:
            number = self.settings.twilio_route_number
            if (not number or number.is_ignored or not is_phone(number.phone_number)
                    or not valid_sid(number.sid, 'PN') or number.twilio_account_sid not in (False, self.account)):
                raise ValidationError('Select an active, synchronized phone number in this account.')
            self.sid, self.address = number.sid, number.phone_number
            if self.target == 'ie1' and self.address.startswith('+1'):
                raise ValidationError('A +1 phone number cannot move to IE1.')
        row = request('US1 sender lookup', self._sender(us).fetch)
        self._verify_sender(row)
        if self.short:
            # SDK 9.14.1's V3 convenience method references an undefined
            # combined variable. Its generated two-argument resource is correct.
            self.route = IsoCountryCodeList(us.routes.v3).get(self.country, self.address)
        else:
            self.route = us.routes.v3.phone_numbers(self.address)
        config = request('SMS processing region', self.route.fetch)
        self._verify_region(config)
        self.current = config.messaging_region
        self.voice = None if self.short else config.voice_region
        return row

    def _check_unused(self, clients):
        if compat.search_count(self.env['connect.message'].sudo(), [
                ('account_sid', '=', self.account), ('direction', '=', 'outgoing'),
                ('status', 'in', ('unconfirmed', 'accepted', 'scheduled', 'queued', 'sending')),
                '|', ('from_number', '=', self.address), ('twilio_actual_sender', '=', self.address)], limit=1):
            raise UserError('Wait for pending sends or cancel scheduled messages before moving this sender.')
        for name, client in clients.items():
            services = client.messaging.v1.services
            page = request('service membership in ' + name, services.page, sender_sid_query=self.sid, page_size=1)
            if list(page) or page.next_page_url:
                raise UserError('A Messaging Service in %s still uses this sender. Review the pool first.'
                                % name.upper())

    def _webhooks(self, target):
        edge = 'dublin' if self.target == 'ie1' else self.settings.twilio_edge or 'ashburn'

        def destination(base=None):
            return callback_url(self.env, 'message', edge=False, base=base) + '#e=' + edge

        wanted = {'sms_url': destination(), 'sms_method': 'POST'}
        fallback = message_fallback(self.env)
        if fallback:
            wanted.update(sms_fallback_url=destination(fallback), sms_fallback_method='POST')
        elif target.sms_fallback_url:
            raise ValidationError('Review the existing fallback in the target region before changing this route.')
        self.before = {key: getattr(target, key, None) for key in wanted}
        self.delta = {key: value for key, value in wanted.items() if self.before[key] != value}
        self.wanted = wanted

    def compare(self):
        require_us1(self.env, 'SMS region management')
        if not self.settings.sudo().auth_token:
            raise ValidationError('Use the active US1 account Auth Token to verify sender ownership.')
        if self.step not in ('webhook', 'region') or self.target not in dict(REGIONS):
            raise ValidationError('Choose an SMS region and one change to review.')
        us = messaging_client(self.settings, services=True)
        us_row = self._identify(us)
        description = (self.country + ' ' if self.short else '') + self.address
        lines = ['%s · %s' % (description, self.sid), 'Current SMS region · ' + self.current.upper()]
        if self.voice:
            lines.append('Voice region · %s (unchanged)' % self.voice.upper())
        if self.current == self.target and self.step == 'region':
            return False, '\n'.join(lines + ['The requested SMS region is already configured.'])
        if not self.settings.twilio_sms_ie_key:
            return False, '\n'.join(lines + ['Enter the dedicated IE1 SMS key pair to check both regions.'])
        ie = self.settings._twilio_client(ie_sms=True, migration=True)
        ie_row = request('IE1 sender lookup', self._sender(ie).fetch)
        self._verify_sender(ie_row)
        clients = {'us1': us, 'ie1': ie}
        target = ie_row if self.target == 'ie1' else us_row
        self._webhooks(target)
        if self.step == 'webhook':
            if not self.delta:
                return False, '\n'.join(lines + ['The target SMS webhook already matches Connect.'])
            self.webhook = self._sender(clients[self.target])
            lines.append('Prepare %s webhook only. The processing region will not change.' % self.target.upper())
            for key, value in self.delta.items():
                previous = self.before[key] or ''
                if key.endswith('_url'):
                    try:
                        previous = urlsplit(previous).hostname if previous else False
                    except ValueError:
                        previous = '(unrecognized host)'
                lines.append('%s    %s → %s' % (key, previous or '—', value))
        else:
            if self.delta:
                return False, '\n'.join(lines + ['Prepare the SMS webhook in %s first.' % self.target.upper()])
            self._check_unused(clients)
            lines.append('SMS region    %s → %s' % (self.current.upper(), self.target.upper()))
            lines.append('Target webhook · ' + self.wanted['sms_url'])
            lines.append('Pause traffic. Allow up to five minutes for the change. Odoo stays in US1.')
        digest = revision(self.account, self.step, self.sid, self.address, self.country, self.voice,
                          self.current, self.target, self.before, self.wanted, self.settings.twilio_sms_ie_key)
        self.digest = digest
        return digest, '\n'.join(lines)

    def publish(self):
        def submit():
            if self.step == 'webhook':
                result = request('regional SMS webhook', self.webhook.update, **self.delta)
                self._verify_sender(result)
                if any(getattr(result, k, None) != v for k, v in self.wanted.items()):
                    raise UserError('Check the target SMS webhook in Twilio before retrying.')
            else:
                result = request('SMS processing region change', self.route.update, messaging_region=self.target)
                self._verify_region(result)
                if result.messaging_region != self.target or not self.short and result.voice_region != self.voice:
                    raise UserError('Check SMS and Voice processing regions in Twilio before retrying.')
            return {'step': self.step, 'target': self.target}

        paid_request(self.env, 'SMS regional routing', self.sid, self.digest, submit)
