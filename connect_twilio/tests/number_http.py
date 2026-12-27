from urllib.parse import unquote, urlsplit
from uuid import uuid4

from .common import response

PHONE = '+12025550144'
NUMBER = 'PN' + 'a' * 32
ADDRESS = 'AD' + '6' * 32
BUNDLE = 'BU' + 'b' * 32
REGULATION = 'RN' + '1' * 32
IDENTITY = 'RI' + '3' * 32


class NumberHTTP:
    def __init__(self, account, phone=PHONE):
        self.account, self.phone = account, phone
        self.prefix = '/2010-04-01/Accounts/%s/' % account
        self.calls = []
        self.timeout = self.lost_get = self.failed_page = False
        self.reject = None
        self.rate = '1.0500'
        self.available = dict(phone_number=phone, iso_country='US', beta=False, address_requirements='none',
                              locality='Washington', capabilities=dict(voice=True, sms=True, mms=False, fax=False))
        self.owned = {}
        self.kind = 'local'
        self.services, self.senders, self.addons, self.registrations = [], [], [], []
        self.country = dict(country='United States', country_code='US', beta=False)
        self.address = dict(sid=ADDRESS, account_sid=account, validated=True, iso_country='US')
        self.bundle = dict(sid=BUNDLE, account_sid=account, status='twilio-approved', regulation_sid=REGULATION)
        self.rule = dict(sid=REGULATION, iso_country='US', number_type='local', end_user_type='business')
        self.lookup = dict(valid=True, phone_number=phone, country_code='US')

    def seed(self, **kw):
        self.owned = dict(sid=NUMBER, phone_number=self.phone, account_sid=self.account, origin='twilio',
                          friendly_name='Head office', emergency_status='Inactive', capabilities=self.available['capabilities'])
        self.owned.update(kw)
        return NUMBER

    @property
    def changes(self):
        return [r for r in self.calls if r[0] != 'GET']

    def __call__(self, method, url, **kwargs):
        path = unquote(urlsplit(url).path)
        data = kwargs.get('params') if method == 'GET' else kwargs.get('data')
        data = data or {}
        self.calls.append((method, path, data))
        if path.startswith('/v2/PhoneNumbers/'):
            return response(self.lookup)
        if path == '/v1/PhoneNumbers/Countries/US':
            return response(dict(country='United States', iso_country='US', price_unit='USD',
                                 phone_number_prices=[dict(number_type=self.kind, current_price=self.rate)]))
        if path == '/v2/RegulatoryCompliance/Bundles/' + BUNDLE:
            return response(self.bundle)
        if path == '/v2/RegulatoryCompliance/Regulations/' + REGULATION:
            return response(self.rule)
        if path == '/v1/Services':
            if self.failed_page:
                return response({'code': 20429, 'message': 'sensitive'}, 429)
            return response({'services': self.services})
        if path == '/v2/Channels/Senders':
            return response({'senders': self.senders})
        if path == '/v1/Tollfree/Verifications':
            return response({'verifications': self.registrations})
        if not path.startswith(self.prefix):
            raise AssertionError('Unexpected URL')
        route = path[len(self.prefix):].removesuffix('.json')
        if route == 'AvailablePhoneNumbers':
            return response({'countries': [self.country]})
        if route == 'AvailablePhoneNumbers/US':
            return response(self.country)
        if route.startswith('AvailablePhoneNumbers/US/'):
            return response({'available_phone_numbers': [self.available] if self.available else []})
        if route == 'Addresses/' + ADDRESS:
            return response(self.address)
        if route == 'IncomingPhoneNumbers/%s/AssignedAddOns' % NUMBER:
            return response({'assigned_add_ons': self.addons})
        if not route.startswith('IncomingPhoneNumbers'):
            raise AssertionError(route)
        if method != 'GET' and self.reject:
            return response({'code': self.reject[1], 'message': 'sensitive'}, self.reject[0])
        if method == 'POST':
            if self.owned:
                raise AssertionError('Duplicate purchase')
            self.seed(friendly_name=data['FriendlyName'], address_sid=data.get('AddressSid'),
                      identity_sid=data.get('IdentitySid'), bundle_sid=data.get('BundleSid'))
            if self.timeout:
                raise TimeoutError('sensitive')
            return response(self.owned, 201)
        if method == 'DELETE':
            if route != 'IncomingPhoneNumbers/' + NUMBER:
                raise AssertionError('Wrong number')
            self.owned = {}
            if self.timeout:
                raise TimeoutError('sensitive')
            return response(None, 204)
        if route.startswith('IncomingPhoneNumbers/PN'):
            if self.lost_get:
                raise TimeoutError('sensitive')
            if not self.owned:
                return response({'code': 20404, 'message': 'sensitive'}, 404)
            return response(self.owned)
        return response({'incoming_phone_numbers': [self.owned] if self.owned else []})

    def add_service(self):
        self.services = [dict(sid='MG' + uuid4().hex, account_sid=self.account)]
