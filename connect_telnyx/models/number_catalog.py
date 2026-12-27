"""Read-only Telnyx DID inventory. Nothing here reserves or buys a number."""
from odoo.addons.connect import compat
from decimal import Decimal, InvalidOperation
import re

import phonenumbers

from odoo import api, models
from odoo.exceptions import UserError, ValidationError

from .utils import has_errors

TYPES = [('local', 'Local'), ('national', 'National'), ('mobile', 'Mobile'), ('toll_free', 'Toll-free')]
FEATURES = ('voice', 'sms', 'mms', 'fax', 'emergency')
NUMBER = re.compile(r'\+[1-9][0-9]{6,14}')
CURRENCY = re.compile(r'[A-Z]{3}')


def money(value, signed=False):
    """Keep unknown amounts distinct from zero and avoid float rounding."""
    try:
        amount = Decimal(str(value))
    except (ValueError, InvalidOperation):
        return False
    if not amount.is_finite() or abs(amount) > 10**9 or amount.as_tuple().exponent < -12:
        return False
    if amount < 0 and not signed:
        return False
    return format(amount, 'f')


def normalize_offer(record):
    costs = record.get('cost_information') or {}
    currency = costs.get('currency') or ''
    features = {item.get('name') if isinstance(item, dict) else item
                for item in record.get('features') or []}
    return {
        'phone': record.get('phone_number') or '',
        'reservable': record.get('reservable') is True,
        'kind': record.get('phone_number_type') or '',
        'features': sorted(features.intersection(FEATURES)),
        'region': ', '.join(dict.fromkeys(r['region_name'] for r in record.get('region_information') or []
                                          if r.get('region_name'))),
        'currency': currency if CURRENCY.fullmatch(currency) else False,
        'upfront': money(costs.get('upfront_cost')), 'monthly': money(costs.get('monthly_cost')),
    }


def national_digits(phone, country):
    prefix = '+' + str(phonenumbers.country_code_for_region(country))
    if not NUMBER.fullmatch(phone) or prefix == '+0' or not phone.startswith(prefix):
        raise ValidationError('The selected number does not match the catalog country.')
    return phone[len(prefix):]


class Catalog(models.Model):
    _inherit = 'connect.settings'

    @api.model
    def _catalog_location(self, country, kind):
        self._telnyx_require_admin()
        if (not isinstance(country, str) or not re.fullmatch('[A-Z]{2}', country)
                or kind not in dict(TYPES)
                or not compat.search_count(self.env['res.country'], [('code', '=', country)], limit=1)):
            raise ValidationError('Select a supported country and number type.')

    @api.model
    def _catalog_balance(self):
        result = self._telnyx_api_request('GET', 'balance', timeout=8)
        if has_errors(result) or not isinstance(result.get('data'), dict):
            raise UserError('Could not verify the Telnyx balance.')
        value = result['data']
        return {'amount': money(value.get('balance'), signed=True),
                'available': money(value.get('available_credit'), signed=True),
                'currency': value.get('currency') or False}

    @api.model
    def telnyx_catalog_info(self, country=False):
        self._telnyx_require_admin()
        country = country or self.env.company.country_id.code or 'US'
        self._catalog_location(country, 'local')
        coverage = self._telnyx_api_request(
            'GET', 'country_coverage/countries/' + country, timeout=10).get('data') or {}
        if country in coverage:
            coverage = coverage[country]
        if len(coverage) == 1 and isinstance(next(iter(coverage.values())), dict):
            coverage = next(iter(coverage.values()))
        types = {kind: (coverage.get(kind) or {}).get('features') or []
                 for kind, _name in TYPES if kind in (coverage.get('phone_number_type') or [])}
        countries = self.env['res.country'].search([('code', '!=', False)], order='name')
        return {'country': country, 'types': TYPES, 'coverage': types, 'balance': self._catalog_balance(),
                'countries': [{'code': c.code, 'name': c.name} for c in countries],
                'company': self.env.company.name,
                'enabled': self._telnyx_binding_state() == 'ready' and self.get_param('telnyx_allow_orders')}

    @api.model
    def _catalog_offers(self, country, kind, starts='', ends='', area='', features=(), consecutive=1,
                        limit=20, reservation=None):
        self._catalog_location(country, kind)
        if (not isinstance(features, (list, tuple)) or not all(f in FEATURES for f in features)
                or any(not isinstance(v, str) or not re.fullmatch('[0-9]{0,15}', v) for v in (starts, ends, area))
                or type(consecutive) is not int or not 1 <= consecutive <= 10):
            raise ValidationError('Use digits for matching and a consecutive range of 1–10.')
        params = {'filter[country_code]': country, 'filter[phone_number_type]': kind,
                  'filter[best_effort]': 'false', 'filter[limit]': limit}
        if reservation == 'eligible':
            params.update({'filter[reservable]': 'true', 'filter[exclude_held_numbers]': 'true'})
        elif reservation == 'held':
            params['filter[only_reserved_numbers]'] = 'true'
        if starts:
            params['filter[phone_number][starts_with]'] = starts
        if ends:
            params['filter[phone_number][ends_with]'] = ends
        if area:
            params['filter[national_destination_code]'] = area
        if features:
            params['filter[features][]'] = sorted(set(features))
        if consecutive > 1:
            params['filter[consecutive]'] = consecutive
        result = self._telnyx_api_request('GET', 'available_phone_numbers', params=params, timeout=12)
        if has_errors(result) or any(has_errors(item) for item in result.get('data') or []):
            raise UserError('Could not verify available numbers and prices.')
        items = []
        for record in result.get('data') or []:
            offer = normalize_offer(record)
            if reservation == 'eligible' and not offer['reservable']:
                continue
            if (not NUMBER.fullmatch(offer['phone']) or offer['kind'] != kind or record.get('best_effort')
                    or not set(features).issubset(offer['features'])):
                continue
            items.append(offer)
        return items

    @api.model
    def telnyx_catalog_search(self, country, kind, starts='', ends='', area='', features=None, consecutive=1,
                              reservable=False):
        self._telnyx_require_admin()
        return self._catalog_offers(country, kind, starts, ends, area, features or [], consecutive,
                                    reservation='eligible' if reservable is True else None)

    @api.model
    def _catalog_exact(self, country, kind, numbers, reservation=None):
        self._catalog_location(country, kind)
        if (not isinstance(numbers, list) or not 1 <= len(numbers) <= 10
                or any(not isinstance(n, str) or not NUMBER.fullmatch(n) for n in numbers)
                or len(set(numbers)) != len(numbers)):
            raise ValidationError('Choose up to ten different phone numbers.')
        offers = []
        for phone in sorted(numbers):
            candidates = self._catalog_offers(country, kind, starts=national_digits(phone, country),
                                               limit=5, reservation=reservation)
            exact = [entry for entry in candidates if entry['phone'] == phone]
            if len(exact) != 1:
                if reservation == 'eligible':
                    raise UserError('A number is not reservable. Search again with the Reservable only filter.')
                raise UserError('A selected number is no longer available. Refresh the catalog.')
            if not all(exact[0][field] is not False for field in ('currency', 'upfront', 'monthly')):
                raise UserError('Telnyx did not return the full price. Check the number in Mission Control.')
            offers.append(exact[0])
        if len({offer['currency'] for offer in offers}) != 1:
            raise ValidationError('Use a separate order for each currency.')
        return offers
