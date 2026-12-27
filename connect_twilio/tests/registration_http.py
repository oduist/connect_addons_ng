"""Registration API responses for the SDK transport, using synthetic data only."""

from urllib.parse import urlsplit
from uuid import uuid4

from .common import response
from .service_http import ACCOUNT, OTHER, PN, SERVICE, ServiceHTTP

BRAND = 'BN' + uuid4().hex
CUSTOMER = 'BU' + uuid4().hex
TRUST = 'BU' + uuid4().hex
VET = 'VT12345678'
CAMPAIGN = 'QE' + uuid4().hex
VERIFY = 'HH' + uuid4().hex
PHONE = '+18005550144'
BRANDS = '/v1/a2p/BrandRegistrations'
BRAND_PATH = BRANDS + '/' + BRAND
VETTINGS = BRAND_PATH + '/Vettings'
CAMPAIGNS = '/v1/Services/' + SERVICE + '/Compliance/Usa2p'
VERIFICATIONS = '/v1/Tollfree/Verifications'
EXTERNAL = '/v1/Services/PreregisteredUsa2p'
USES = '/v1/Services/Usecases'


def page(key, rows):
    return response({key: rows, 'meta': {'key': key, 'next_page_url': None}})


class RegistrationHTTP(ServiceHTTP):
    def __init__(self):
        super().__init__()
        self.phone.update(phone_number=PHONE)
        self.brand = dict(account_sid=ACCOUNT, sid=BRAND, customer_profile_bundle_sid=CUSTOMER,
                          a2p_profile_bundle_sid=TRUST, status='APPROVED', brand_type='SOLE_PROPRIETOR')
        self.vetting = dict(account_sid=ACCOUNT, brand_sid=BRAND, brand_vetting_sid=VET,
                            vetting_provider='campaign-verify', vetting_status='SUCCESS', vetting_id='private-token')
        self.campaign = dict(account_sid=ACCOUNT, messaging_service_sid=SERVICE, brand_registration_sid=BRAND,
                             sid=CAMPAIGN, campaign_status='FAILED', is_externally_registered=False,
                             errors=[{'error_code': 30886, 'message': 'Check the opt-in flow at https://private.test'}])
        self.verification = dict(account_sid=ACCOUNT, sid=VERIFY, customer_profile_sid=CUSTOMER,
                                 trust_product_sid=TRUST, tollfree_phone_number_sid=PN, tollfree_phone_number=PHONE,
                                 status='TWILIO_REJECTED', edit_allowed=True, edit_expiration='2099-01-01T00:00:00Z',
                                 rejection_reasons=[{'code': 30499, 'reason': 'Missing proof of opt-in'}])
        self.populated = True
        self.paginate = False
        self.wrong = False
        self.uncertain = False
        self.reject = None

    def __call__(self, method, url, **kwargs):
        path = urlsplit(url).path
        if not path.startswith((BRANDS, CAMPAIGNS, VERIFICATIONS, USES, EXTERNAL)):
            return super().__call__(method, url, **kwargs)
        body, params = kwargs.get('data') or {}, kwargs.get('params') or {}
        self.calls.append((method, path, body, params))
        if self.failure == path:
            return response({'code': 20403, 'message': 'private failure'}, 403)
        if method != 'GET' and self.uncertain:
            raise TimeoutError('secret token')
        if method != 'GET' and self.reject:
            return response({'code': self.reject[1], 'message': 'private'}, self.reject[0])
        if method == 'GET':
            if path == BRAND_PATH:
                return response(self.brand)
            if path == VETTINGS + '/' + VET:
                return response(self.vetting)
            if path == CAMPAIGNS + '/' + CAMPAIGN:
                return response(self.campaign)
            if path == VERIFICATIONS + '/' + VERIFY:
                return response(self.verification)
            if path == USES:
                return response({'usecases': [{'usecase': 'notifications', 'description': 'Order updates'}]})
            if path == CAMPAIGNS + '/Usecases':
                return response({'us_app_to_person_usecases': [{'code': '2FA', 'name': 'Login verification'}]})
            key, row = {BRANDS: ('data', self.brand), VETTINGS: ('data', self.vetting),
                        CAMPAIGNS: ('compliance', self.campaign), VERIFICATIONS: ('verifications', self.verification)}[path]
            if self.paginate and not params.get('PageToken'):
                return response({key: [], 'meta': {'key': key, 'next_page_url': path + '?Page=1&PageToken=next'}})
            return page(key, [row] if self.populated else [])
        if method == 'DELETE':
            return response(status=204)
        account = OTHER if self.wrong else ACCOUNT
        if path in (BRAND_PATH, BRANDS):
            return response(dict(self.brand, account_sid=account, status='PENDING'), 201 if path == BRANDS else 202)
        if path == BRAND_PATH + '/SmsOtp':
            return response({'account_sid': account, 'brand_registration_sid': BRAND}, 201)
        if path == VETTINGS:
            return response(dict(self.vetting, account_sid=account, vetting_status='PENDING'), 201)
        if path == EXTERNAL:
            return response(dict(account_sid=account, sid=CAMPAIGN, messaging_service_sid=SERVICE,
                                 campaign_id=body['CampaignId']), 201)
        if path.startswith(CAMPAIGNS):
            return response(dict(self.campaign, account_sid=account, campaign_status='IN_PROGRESS', errors=[]),
                            201 if path == CAMPAIGNS else 200)
        if path.startswith(VERIFICATIONS):
            return response(dict(self.verification, account_sid=account, status='PENDING_REVIEW',
                                 edit_allowed=False, rejection_reasons=[]), 201 if path == VERIFICATIONS else 202)
        raise AssertionError((method, path))
