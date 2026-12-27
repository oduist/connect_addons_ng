from unittest.mock import patch
from urllib.parse import urlsplit, unquote
from uuid import uuid4

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged

from .common import TwilioTestCommon, response
from ..models.pricing import PRODUCTS, amount
from ..models.twilio_api import TwilioTransport


TO = '+12025550144'
ORIGIN = '+442079460144'


class PricingHTTP:
    def __init__(self):
        self.calls = []
        self.override = {}
        self.page_error = self.foreign = False

    def __call__(self, method, url, **kwargs):
        parsed = urlsplit(url)
        path = unquote(parsed.path)
        params = kwargs.get('params') or {}
        self.calls.append((method, path, params))
        if method != 'GET' or parsed.netloc != 'pricing.twilio.com':
            raise AssertionError('unexpected pricing request')
        base = dict(country='United States', iso_country='US', price_unit='USD')
        if path.endswith('/Countries'):
            first = not params.get('PageToken')
            if not first and self.page_error:
                return response({'code': 20429, 'message': 'sensitive'}, 429)
            rows = [base] if first else [dict(country='Canada', iso_country='CA')]
            link = 'https://other.invalid/numbers' if self.foreign else url
            return response({'countries': rows, 'meta': {'key': 'countries',
                             'next_page_url': link + '?Page=1&PageToken=second' if first else None}})
        local = dict(number_type='local', base_price='0.0100', current_price='0.0085')
        us = dict(base_price='0.027', current_price='0.016', origination_prefixes=['44', '33'],
                  destination_prefixes=['1202'], friendly_name='Washington DC')
        other = dict(us, current_price='0.021', origination_prefixes=['ROW'])
        na = dict(base_price=None, current_price=None, number_type=None)
        if path.endswith('/Countries/US'):
            if path.startswith('/v1/Messaging/'):
                base.update(inbound_sms_prices=[local], outbound_sms_prices=[
                    dict(mcc='310', mnc='001', carrier='Mobile network', prices=[local, dict(local, number_type='short code',
                                                                                            current_price='0')])])
            elif path.startswith('/v1/PhoneNumbers/'):
                base.update(phone_number_prices=[dict(local, current_price='1.00', base_price='1.25')])
            elif path.startswith('/v2/Trunking/'):
                base.update(originating_call_prices=[local], terminating_prefix_prices=[us, other])
            elif path.startswith('/v1/Voice/'):
                base.update(inbound_call_prices=[local], outbound_prefix_prices=[dict(local, prefixes=['1202'])])
            else:
                base.update(inbound_call_prices=[local], outbound_prefix_prices=[us, other])
        elif path == '/v1/Voice/Numbers/' + TO:
            base.update(number=TO, inbound_call_price=na, outbound_call_price=local)
        elif path in ('/v2/Voice/Numbers/' + TO, '/v2/Trunking/Numbers/' + TO):
            base.update(destination_number=TO, origination_number=params.get('OriginationNumber'))
            if '/Voice/' in path:
                base.update(inbound_call_price=na, outbound_call_prices=[us])
            else:
                base.update(originating_call_price=na, terminating_prefix_prices=[us])
        else:
            raise AssertionError('unexpected product')
        return response(dict(base, **self.override))


@tagged('at_install', '-post_install')
class TestPricing(TwilioTestCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.settings = cls.env['connect.settings'].search([], limit=1)
        cls.settings.write(dict(account_sid='AC' + uuid4().hex, auth_token=uuid4().hex, twilio_region='us1'))
        cls.operator = new_test_user(cls.env, login='pricing-user', groups='base.group_user,connect.group_user')

    def setUp(self):
        super().setUp()
        self.api = PricingHTTP()
        self.startPatcher(patch.object(TwilioTransport, 'request', side_effect=self.api))

    def _lookup(self, product, mode='country', **kwargs):
        self.settings.write(dict(twilio_rate_product=product, twilio_rate_mode=mode, twilio_rate_iso='us',
                                 **{'twilio_rate_' + k: v for k, v in kwargs.items()}))
        self.settings.action_twilio_rates()
        return self.settings.twilio_rate_result

    def test_paged_market_directories_for_all_products(self):
        for product in PRODUCTS:
            result = self._lookup(product, 'directory')
            self.assertIn('2 supported markets', result)
            self.assertIn('CA · Canada', result)
        self.assertEqual(len(self.api.calls), 10)

    def test_country_price_bands_include_all_rates(self):
        for product, label in [('voice', 'from 44, 33 · to 1202'), ('legacy', 'to 1202'),
                               ('trunk', 'Termination'), ('numbers', 'Rental · local · current 1.00'),
                               ('sms', 'MCC 310 / MNC 001')]:
            result = self._lookup(product)
            self.assertIn(label, result)
            self.assertIn('USD', result)
            if product in ('voice', 'trunk'):
                self.assertIn('ROW', result)
                self.assertIn('base 0.027', result)
            if product == 'sms':
                self.assertIn('short code · current 0 ·', result)

    def test_number_lookup_clears_inputs_and_keeps_null_distinct(self):
        for product in ('voice', 'trunk', 'legacy'):
            for origin in ([False] if product == 'legacy' else [False, ORIGIN]):
                result = self._lookup(product, 'number', number=TO, origin=origin)
                self.assertIn('To …0144', result)
                self.assertIn('current unavailable', result)
                self.assertNotIn(TO, result)
                self.assertNotIn(ORIGIN, result)
                self.assertEqual(self.api.calls[-1][2].get('OriginationNumber') or False, origin)
                self.assertFalse(self.settings.twilio_rate_origin)
                self.assertFalse(self.settings.twilio_rate_number)

    def test_small_numeric_price_has_no_exponent(self):
        self.assertEqual(amount(0.00005), '0.00005')
        self.assertEqual(amount(1), '1')
        for value in (float('nan'), float('inf'), -0.01, True):
            with self.assertRaises(UserError):
                amount(value)

    def test_invalid_queries_and_regional_fallback(self):
        for product, number, origin in [('voice', '123', False), ('legacy', TO, ORIGIN), ('sms', TO, False)]:
            with self.assertRaises(ValidationError):
                self._lookup(product, 'number', number=number, origin=origin)
        self.settings.twilio_region = 'ie1'
        with self.assertRaises(ValidationError):
            self._lookup('numbers')
        self.assertFalse(self.api.calls)

    def test_unrelated_or_malformed_result_is_not_a_quote(self):
        for key, value in [('price_unit', None), ('iso_country', 'CA'),
                           ('outbound_prefix_prices', [{'current_price': 'NaN'}])]:
            self.api.override = {key: value}
            with self.assertRaises(UserError):
                self._lookup('voice')
        self.api.override = {'origination_number': TO}
        with self.assertRaises(UserError):
            self._lookup('voice', 'number', number=TO, origin=ORIGIN)
        self.assertFalse(self.settings.twilio_rate_result)

    def test_failure_does_not_store_partial_directory_or_remote_url(self):
        self.api.page_error = True
        with self.assertRaises(UserError) as caught:
            self._lookup('numbers', 'directory')
        self.assertNotIn('sensitive', str(caught.exception))
        self.api.foreign = True
        with self.assertRaises(UserError):
            self._lookup('voice', 'directory')
        self.assertEqual(len(self.api.calls), 3)
        self.assertFalse(self.settings.twilio_rate_result)

    def test_no_operator_or_webhook_access_or_manufactured_quote(self):
        for user in (self.operator, self.env.ref('connect.user_connect_webhook')):
            with self.assertRaises(AccessError):
                self.settings.with_user(user).action_twilio_rates()
            with self.assertRaises(AccessError):
                self.settings.with_user(user).read(['twilio_rate_result'])
        with self.assertRaises(AccessError):
            self.settings.twilio_rate_result = 'override'
        self.assertFalse(self.api.calls)

    def test_account_and_inputs_clear_stale_rate(self):
        self.assertTrue(self._lookup('voice'))
        self.settings.twilio_rate_iso = 'CA'
        self.assertFalse(self.settings.twilio_rate_result)
        self.assertTrue(self._lookup('trunk'))
        self.settings.account_sid = 'AC' + uuid4().hex
        self.assertFalse(self.settings.twilio_rate_result)
