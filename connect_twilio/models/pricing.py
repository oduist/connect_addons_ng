"""Read the account's published price bands without writing ledger charges (ADR-120)."""

from decimal import Decimal
import re

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .catalog import ADMIN
from .twilio_api import account_sid, read_pages, reload_form, request, require_admin, require_us1, valid_sid
from .whatsapp import is_phone

PRODUCTS = {
    'voice': 'Voice v2 · per minute',
    'sms': 'SMS v1 · per segment',
    'numbers': 'Phone numbers v1 · monthly',
    'trunk': 'Elastic SIP Trunking v2 · per minute',
    'legacy': 'Voice v1 · per minute (compatibility)',
}
MODES = [('directory', 'List supported countries'), ('country', 'Country rates'), ('number', 'Number rates')]
ERROR = 'Twilio returned incomplete or unexpected pricing data.'
UNAVAILABLE = 'unavailable'


def display(value, size=130):
    if not isinstance(value, str) or not value.strip() or len(value) > size or not value.isprintable():
        raise UserError(ERROR)
    return value.strip()


def entered(value, size):
    """Explain a rejected form value instead of blaming the provider's data."""
    try:
        return display(value, size)
    except UserError:
        raise ValidationError('Enter 1 to %d printable characters on a single line.' % size) from None


def amount(price):
    if price is None:
        return UNAVAILABLE
    if isinstance(price, (int, float)):
        # str() alone returns an exponent for small floats such as 0.00005.
        price = format(Decimal(str(price)), 'f') if type(price) is not bool else ''
    if not isinstance(price, str) or not re.fullmatch(r'[0-9]{1,14}(?:\.[0-9]{1,18})?', price):
        raise UserError(ERROR)
    return price


def market(row, expected=None):
    if (not re.fullmatch('[A-Z]{2}', row.iso_country or '')
            or expected and row.iso_country != expected):
        raise UserError('Twilio returned an unexpected pricing market.')
    return '%s · %s' % (row.iso_country, display(row.country))


def bands(rows, label, *, numbers=False):
    if rows is None:
        rows = []
    if not isinstance(rows, list) or len(rows) > 5000:
        raise UserError(ERROR)
    if not rows:
        return [label + ' · no rates returned']
    output = []
    for row in rows:
        if not isinstance(row, dict) or not {'base_price', 'current_price'}.intersection(row):
            raise UserError(ERROR)
        parts = [label]
        if row.get('number_type'):
            parts.append(display(row['number_type']))
        if row.get('friendly_name') and not numbers:
            parts.append(display(row['friendly_name'], 255))
        for key, direction in [('origination_prefixes', 'from'), ('destination_prefixes', 'to'), ('prefixes', 'to')]:
            values = row.get(key)
            if values is None:
                continue
            if (not isinstance(values, list) or not values
                    or any(not re.fullmatch(r'(?:[+]?[0-9]{1,15}|ALL|ROW)', display(v)) for v in values)):
                raise UserError(ERROR)
            parts.append(direction + ' ' + ', '.join(values))
        parts.append('current ' + amount(row.get('current_price')))
        parts.append('base ' + amount(row.get('base_price')))
        output.append(' · '.join(parts))
    return output


def country_rates(row, product):
    if product == 'numbers':
        return bands(row.phone_number_prices, 'Rental')
    if product == 'sms':
        lines = bands(row.inbound_sms_prices, 'Receive')
        outbound = row.outbound_sms_prices
        if outbound is not None and not isinstance(outbound, list):
            raise UserError(ERROR)
        if not outbound:
            return lines + ['Send · no rates returned']
        for route in outbound:
            if not isinstance(route, dict):
                raise UserError(ERROR)
            label = 'Send · %s · MCC %s / MNC %s' % tuple(
                display(route.get(key) or 'unspecified') for key in ('carrier', 'mcc', 'mnc'))
            lines.extend(bands(route.get('prices'), label))
        return lines
    if product == 'trunk':
        return (bands(row.originating_call_prices, 'Origination')
                + bands(row.terminating_prefix_prices, 'Termination'))
    return bands(row.inbound_call_prices, 'Inbound') + bands(row.outbound_prefix_prices, 'Outbound')


def number_rates(row, product):
    inbound = row.originating_call_price if product == 'trunk' else row.inbound_call_price
    lines = bands([inbound] if inbound else [], 'Origination' if product == 'trunk' else 'Inbound', numbers=True)
    if product == 'trunk':
        return lines + bands(row.terminating_prefix_prices, 'Termination', numbers=True)
    if product == 'legacy':
        outbound = [row.outbound_call_price] if row.outbound_call_price else []
    else:
        outbound = row.outbound_call_prices
    return lines + bands(outbound, 'Outbound', numbers=True)


def pricing(client, product, mode, *, iso=None, number=None, origin=None):
    """The SDK places v2 Trunking resources directly on the version object."""
    if product not in PRODUCTS:
        raise ValidationError('Select a pricing product.')
    if product == 'voice':
        api = client.pricing.v2.voice
    elif product == 'trunk':
        api = client.pricing.v2
    else:
        api = getattr(client.pricing.v1, {'legacy': 'voice', 'sms': 'messaging', 'numbers': 'phone_numbers'}[product])
    if mode == 'directory':
        rows = read_pages(api.countries, 'pricing countries')
        markets = sorted(market(r) for r in rows)
        if len(set(r.iso_country for r in rows)) != len(markets):
            raise UserError('Twilio returned duplicate pricing markets.')
        return ['%d supported markets' % len(markets)] + markets
    if mode == 'country':
        iso = (iso or '').strip().upper()
        if not re.fullmatch('[A-Z]{2}', iso):
            raise ValidationError('Enter the two-letter ISO country code.')
        row = request('country rates', api.countries(iso).fetch)
        lines = [market(row, iso)]
        rates = country_rates(row, product)
    elif mode == 'number':
        if (product not in ('voice', 'legacy', 'trunk') or not is_phone(number)
                or origin and (product == 'legacy' or not is_phone(origin))):
            raise ValidationError('Use E.164 numbers. Only v2 Voice and Trunking support an origin.')
        row = request('number rates', api.numbers(number).fetch, **({'origination_number': origin} if origin else {}))
        if (row.number != number if product == 'legacy' else
                row.destination_number != number or (row.origination_number or False) != (origin or False)):
            raise UserError('Twilio returned prices for a different number or origin.')
        lines = [market(row), 'To …%s' % number[-4:] + (' · from …%s' % origin[-4:] if origin else '')]
        rates = number_rates(row, product)
    else:
        raise ValidationError('Select a pricing lookup.')
    if not re.fullmatch('[A-Z]{3}', row.price_unit or ''):
        raise UserError('Check the pricing currency in Twilio.')
    return lines + [row.price_unit] + rates


class Settings(models.Model):
    _inherit = 'connect.settings'

    twilio_rate_product = fields.Selection(list(PRODUCTS.items()), 'Pricing product', groups=ADMIN, default='voice')
    twilio_rate_mode = fields.Selection(MODES, 'Price lookup', groups=ADMIN, default='country')
    twilio_rate_iso = fields.Char('Pricing country (ISO)', groups=ADMIN)
    twilio_rate_number = fields.Char('Price destination', groups=ADMIN, copy=False)
    twilio_rate_origin = fields.Char('Price origin', groups=ADMIN, copy=False)
    twilio_rate_result = fields.Text('Twilio price bands', readonly=True, copy=False, groups=ADMIN)

    @api.onchange('twilio_rate_product', 'twilio_rate_mode')
    def _onchange_rate_product(self):
        if self.twilio_rate_mode == 'number' and self.twilio_rate_product in ('numbers', 'sms'):
            self.twilio_rate_mode = 'country'
        self.twilio_rate_result = self.twilio_rate_origin = self.twilio_rate_number = False

    def write(self, vals):
        if 'twilio_rate_result' in vals:
            raise AccessError('Refresh account rates using the pricing action.')
        changed = any(k in vals and any(row[k] != vals[k] for row in self) for k in ('account_sid', 'twilio_region'))
        if changed or any(k.startswith('twilio_rate_') for k in vals):
            vals = dict(vals, twilio_rate_result=False)
            if changed:
                vals.update(twilio_rate_number=False, twilio_rate_origin=False)
            elif 'twilio_rate_mode' in vals or 'twilio_rate_product' in vals:
                vals.setdefault('twilio_rate_number', False)
                vals.setdefault('twilio_rate_origin', False)
        return super().write(vals)

    def action_twilio_rates(self):
        require_admin(self)
        self.ensure_one()
        require_us1(self.env, 'Pricing')
        if not valid_sid(account_sid(self.env), 'AC'):
            raise ValidationError('Select a Twilio account.')
        client = self.get_client()
        client.region = client.edge = None
        lines = pricing(client, self.twilio_rate_product, self.twilio_rate_mode, iso=self.twilio_rate_iso,
                        number=self.twilio_rate_number, origin=self.twilio_rate_origin)
        result = '\n'.join([PRODUCTS[self.twilio_rate_product], '%s UTC' % fields.Datetime.now()] + lines)
        if len(result) > 2_000_000:
            raise UserError('The complete price list is too large to display in Connect.')
        super().write({'twilio_rate_result': result, 'twilio_rate_number': False, 'twilio_rate_origin': False})
        return reload_form()
