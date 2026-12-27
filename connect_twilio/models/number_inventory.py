"""Read the number market, current prices and exact account ownership."""

import re
from datetime import datetime, timezone

from odoo.exceptions import UserError, ValidationError

from .catalog import check_rows
from .pricing import amount, display, entered, market
from .twilio_api import read_pages, request, valid_sid
from .whatsapp import is_phone

TYPES = {
    'local': 'Local', 'mobile': 'Mobile', 'toll_free': 'Toll free', 'national': 'National',
    'voip': 'VoIP', 'shared_cost': 'Shared cost', 'machine_to_machine': 'Machine to machine',
}
TYPED = {'local', 'mobile', 'toll_free'}
CHANNELS = ('voice', 'sms', 'mms', 'fax')
REQUIREMENTS = {'none', 'local', 'foreign', 'any'}
INVALID = 'Twilio returned unexpected phone number data. Check the account and market.'


def canonical(value):
    return re.sub('[-_ ]', '', value or '').lower()


def checked(value, prefix):
    if not valid_sid(value, prefix):
        raise ValidationError('Enter a valid %s SID.' % prefix)
    return value


def moment(value):
    """The SDK keeps a timestamp it cannot parse, such as one with fractional seconds, as text."""
    if not value:
        return None
    if isinstance(value, str):
        # Python 3.10 and older read only 3 or 6 fractional digits, no Z and
        # no offset without a colon.
        value = re.sub(r'\.(\d+)', lambda part: '.' + part[1][:6].ljust(6, '0'), value.replace('Z', '+00:00'))
        value = re.sub(r'(:\d\d(?:\.\d+)?[+-]\d\d)(\d\d)$', r'\1:\2', value)
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            raise UserError(INVALID) from None
    if not isinstance(value, datetime):
        raise UserError(INVALID)
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def verify(row, account, sid, prefix):
    if row.account_sid != account or row.sid != checked(sid, prefix):
        raise UserError(INVALID)


def capabilities(item):
    result = {}
    if not isinstance(item, dict):
        raise UserError(INVALID)
    for key, flag in item.items():
        name = key.lower()
        if name in CHANNELS:
            if type(flag) is not bool or name in result:
                raise UserError(INVALID)
            result[name] = flag
    if not result:
        raise UserError(INVALID)
    return [ch for ch in CHANNELS if result.get(ch)]


def country(row, expected=None):
    if (not re.fullmatch('[A-Z]{2}', row.country_code or '') or expected and row.country_code != expected
            or type(row.beta) is not bool):
        raise UserError(INVALID)
    return '%s · %s%s' % (row.country_code, display(row.country), ' · beta' if row.beta else '')


class Inventory:
    def __init__(self, client, order):
        # Country pricing, Lookup and regulatory resources use the global domains.
        client.region = client.edge = None
        self.client, self.order = client, order
        self.account, self.iso = order.account_sid, order.country_id.code
        self.kind, self.phone = order.number_type, order.phone
        if client.account_sid != self.account:
            raise UserError(INVALID)

    def market(self):
        if not re.fullmatch('[A-Z]{2}', self.iso or '') or self.kind not in TYPES:
            raise ValidationError('Choose a country and number type.')

    def countries(self):
        rows = read_pages(self.client.available_phone_numbers, 'number markets')
        if len(set(r.country_code for r in rows)) != len(rows):
            raise UserError(INVALID)
        return sorted(country(row) for row in rows)

    def price(self):
        self.market()
        row = request('monthly rental', self.client.pricing.v1.phone_numbers.countries(self.iso).fetch)
        market(row, self.iso)
        if not re.fullmatch('[A-Z]{3}', row.price_unit or '') or not isinstance(row.phone_number_prices, list):
            raise UserError('Twilio did not return a rental price in this market.')
        matching = [item.get('current_price') for item in row.phone_number_prices
                    if isinstance(item, dict) and canonical(item.get('number_type')) == canonical(self.kind)]
        if len(matching) != 1 or matching[0] is None:
            raise ValidationError('No single current rate for this number type. Check Pricing in Twilio.')
        return '%s %s per month' % (amount(matching[0]), row.price_unit)

    def lookup(self):
        if not is_phone(self.phone):
            raise ValidationError('Enter an exact E.164 phone number including + and the country code.')
        row = request('basic number validation', self.client.lookups.v2.phone_numbers(self.phone).fetch)
        if type(row.valid) is not bool:
            raise UserError(INVALID)
        if not row.valid:
            return False
        if row.phone_number != self.phone or not re.fullmatch('[A-Z]{2}', row.country_code or ''):
            raise UserError(INVALID)
        return row.country_code

    def available(self, *, selection=False):
        self.market()
        resource = self.client.available_phone_numbers(self.iso)
        row = request('number market', resource.fetch)
        info = country(row, self.iso)
        filters = {name + '_enabled': True for name in CHANNELS if self.order['need_' + name]}
        filters['beta'] = self.order.include_beta
        if selection:
            if not is_phone(self.phone):
                raise ValidationError('Enter an exact E.164 number from your search results.')
            filters['contains'] = self.phone
        else:
            area, pattern = self.order.area_code, self.order.contains
            if area:
                if self.iso not in ('US', 'CA') or not re.fullmatch('[2-9][0-9]{2}', area):
                    raise ValidationError('Use a three-digit US or Canadian area code.')
                filters['area_code'] = int(area)
            if pattern:
                if not re.fullmatch(r'[+]?[a-zA-Z0-9]{2,15}[$]?', pattern) or len(pattern) > 16:
                    raise ValidationError('Use 2 to 15 digits or letters, optionally starting with + or ending in $.')
                filters['contains'] = pattern
            for name in ('in_region', 'in_postal_code', 'in_locality'):
                if self.order[name]:
                    filters[name] = entered(self.order[name], 64)
            if self.order.no_address:
                filters['exclude_all_address_required'] = True
        page = request('available numbers', getattr(resource, self.kind).page, page_size=20, **filters)
        result = {}
        for item in page:
            phone = item.phone_number
            if (not is_phone(phone) or item.iso_country != self.iso or phone in result or len(result) >= 20
                    or item.address_requirements not in REQUIREMENTS or type(item.beta) is not bool):
                raise UserError(INVALID)
            caps = capabilities(item.capabilities)
            if ((item.beta or row.beta) and not self.order.include_beta
                    or self.order.no_address and item.address_requirements != 'none'
                    or any(self.order['need_' + name] and name not in caps for name in CHANNELS)):
                continue
            result[phone] = dict(caps=caps, address=item.address_requirements, beta=item.beta,
                                 locality=display(item.locality) if item.locality else '')
        return info, result

    def endpoint(self):
        incoming = self.client.incoming_phone_numbers
        return getattr(incoming, self.kind) if self.kind in TYPED else incoming

    def owned(self, *, typed=False):
        if not is_phone(self.phone):
            raise ValidationError('Specify the complete number with its country code.')
        api = self.endpoint() if typed else self.client.incoming_phone_numbers
        rows = read_pages(api, 'owned numbers', phone_number=self.phone)
        exact = [row for row in check_rows(rows, 'PN', self.account, 'number') if row.phone_number == self.phone]
        if len(exact) > 1:
            raise UserError('Twilio returned multiple owners. Resolve the number in Twilio.')
        return exact[0].sid if exact else None

    def fetch(self, sid, *, missing=False):
        resource = self.client.incoming_phone_numbers(checked(sid, 'PN'))
        row = request('owned number', resource.fetch, allow_missing=missing)
        if row is not None:
            verify(row, self.account, sid, 'PN')
            if row.phone_number != self.phone:
                raise UserError(INVALID)
        return row

    def address(self, sid, requirement):
        row = request('number address', self.client.addresses(checked(sid, 'AD')).fetch)
        verify(row, self.account, sid, 'AD')
        if (row.validated is not True or not re.fullmatch('[A-Z]{2}', row.iso_country or '')
                or requirement == 'local' and row.iso_country != self.iso
                or requirement == 'foreign' and row.iso_country == self.iso):
            raise ValidationError('Use a validated address that matches the number’s country requirement.')
        return (sid, row.iso_country, row.date_updated)

    def bundle(self, sid):
        api = self.client.numbers.v2.regulatory_compliance
        row = request('registration bundle', api.bundles(checked(sid, 'BU')).fetch)
        verify(row, self.account, sid, 'BU')
        until = moment(row.valid_until)
        if row.status != 'twilio-approved' or until and until <= datetime.now(timezone.utc):
            raise ValidationError('Use an unexpired, Twilio-approved regulatory bundle.')
        rule = request('phone number regulation', api.regulations(checked(row.regulation_sid, 'RN')).fetch)
        if (rule.sid != row.regulation_sid or rule.iso_country != self.iso
                or canonical(rule.number_type) != canonical(self.kind)
                or self.order.end_user_type and rule.end_user_type != self.order.end_user_type):
            raise ValidationError('The registration bundle does not match this market, number type or end user.')
        return (sid, rule.sid, until, rule.end_user_type)


def describe(phone, item):
    caps = ' / '.join(ch.upper() for ch in item['caps']) or 'no advertised channels'
    return ' · '.join(filter(None, (phone, item['locality'], caps, 'address ' + item['address'],
                                     'beta' if item['beta'] else '')))
