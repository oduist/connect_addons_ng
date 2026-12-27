"""HTTP fixtures for the real Twilio SDK. No live credentials, requests or senders."""

import re
from urllib.parse import urlsplit
from uuid import uuid4

from .common import fixture_number, response

ACCOUNT = 'AC' + '1' * 32
OTHER = 'AC' + '2' * 32
PREFIX = '/2010-04-01/Accounts/' + ACCOUNT
SERVICE = 'MG' + uuid4().hex
PN = 'PN' + uuid4().hex
SC = 'SC' + uuid4().hex
XE = 'XE' + uuid4().hex
AI = 'AI' + uuid4().hex
DEST = 'AI' + uuid4().hex
PHONE = fixture_number(61)
WA = 'whatsapp:' + fixture_number(62)
KINDS = {
    'PhoneNumbers': ('phone_numbers', PN, {'phone_number': PHONE, 'capabilities': ['SMS', 'MMS']}),
    'ShortCodes': ('short_codes', SC, {'short_code': '44220', 'capabilities': ['SMS']}),
    'ChannelSenders': ('senders', XE, {'sender': WA, 'sender_type': 'WhatsApp'}),
    'AlphaSenders': ('alpha_senders', AI, {'alpha_sender': 'Connect'}),
    'DestinationAlphaSenders': ('alpha_senders', DEST, {'alpha_sender': 'Support', 'iso_country_code': 'GB'}),
}


def values(body):
    return {re.sub('([A-Z])', r'_\1', key).lower().lstrip('_'):
            {'true': True, 'false': False}.get(str(val), val) for key, val in body.items()}


def missing():
    return response({'code': 20404, 'message': 'Missing'}, 404)


class ServiceHTTP:
    def __init__(self):
        self.calls = []
        self.failure = None
        self.service = {
            'sid': SERVICE, 'account_sid': ACCOUNT, 'friendly_name': 'Customer care',
            'usecase': 'notifications', 'area_code_geomatch': True, 'smart_encoding': False,
            'sticky_sender': True, 'validity_period': 36000, 'mms_converter': False,
            'inbound_request_url': 'https://other.example.org/path?hidden=value',
            'inbound_method': 'GET', 'fallback_method': 'GET', 'fallback_url': None,
            'status_callback': 'https://other.example.org/path?key=private',
            'use_inbound_webhook_on_number': True, 'us_app_to_person_registered': False,
        }
        self.short = {'sid': SC, 'short_code': '44220', 'friendly_name': 'Orders',
                      'account_sid': ACCOUNT, 'sms_url': 'https://legacy.example.org/sms?private', 'sms_method': 'GET'}
        self.phone = {'sid': PN, 'phone_number': PHONE, 'account_sid': ACCOUNT,
                      'capabilities': {'SMS': True, 'MMS': True}, 'sms_url': 'https://legacy.example.org/phone'}
        self.members = {}
        for path, (_, sid, data) in KINDS.items():
            parent = 'messaging_service_sid' if path == 'ChannelSenders' else 'service_sid'
            self.members[path] = dict(data, sid=sid, account_sid=ACCOUNT, **{parent: SERVICE})
        self.pool = set(KINDS)
        self.other_owner = False

    @property
    def changes(self):
        return [(method, path, body) for method, path, body, _ in self.calls if method != 'GET']

    def __call__(self, method, url, **kwargs):
        path = urlsplit(url).path
        body, params = kwargs.get('data') or {}, kwargs.get('params') or {}
        self.calls.append((method, path, body, params))
        if path == self.failure:
            return response({'code': 20403, 'message': 'private response text'}, 403)
        if path == '/v1/Services':
            if method == 'POST':
                self.service.update(values(body))
                return response(self.service, 201)
            rows = [self.service]
            if params.get('SenderSidQuery'):
                sid = params['SenderSidQuery']
                rows = [self.service] if self.other_owner or any(
                    self.members[key]['sid'] == sid for key in self.pool) else []
            if params.get('FriendlyNameQuery'):
                rows = [r for r in rows if params['FriendlyNameQuery'].lower() in r['friendly_name'].lower()]
            return response({'services': rows, 'meta': {'key': 'services', 'next_page_url': None}})
        if path == '/v1/Services/' + SERVICE:
            if method == 'DELETE':
                return response(status=204)
            if method == 'POST':
                self.service.update(values(body))
            return response(self.service)
        if path == PREFIX + '/SMS/ShortCodes.json':
            return response({'short_codes': [self.short], 'next_page_uri': None})
        if path == PREFIX + '/SMS/ShortCodes/' + SC + '.json':
            if method == 'POST':
                self.short.update(values(body))
            return response(self.short)
        if path == PREFIX + '/IncomingPhoneNumbers/' + PN + '.json':
            return response(self.phone)
        if path == '/v2/Channels/Senders/' + XE:
            return response({'sid': XE, 'sender_id': WA, 'status': 'ONLINE'})
        if path == '/v1/LinkShortening/MessagingServices/' + SERVICE + '/Domain':
            return missing()
        if path.startswith('/v1/Services/' + SERVICE + '/'):
            key, _, sid = path.split('/', 4)[4].partition('/')
            member = self.members[key]
            if sid:
                if sid != member['sid'] or key not in self.pool:
                    return missing()
                if method == 'DELETE':
                    self.pool.remove(key)
                    return response(status=204)
                return response(member)
            if method == 'POST':
                self.pool.add(key)
                if body.get('AlphaSender'):
                    member.update(alpha_sender=body['AlphaSender'], iso_country_code=body.get('IsoCountryCode'))
                return response(member, 201)
            return response({KINDS[key][0]: [member] if key in self.pool else [], 'meta': {'key': KINDS[key][0], 'next_page_url': None}})
        raise AssertionError((method, path))


class ServiceSendHTTP(ServiceHTTP):
    def __init__(self):
        super().__init__()
        self.sent = {}
        self.assigned = False
        self.on_send = None
        self.unsubscribed = False

    def __call__(self, method, url, **kwargs):
        path = urlsplit(url).path
        if not path.startswith(PREFIX + '/Messages'):
            return super().__call__(method, url, **kwargs)
        body = kwargs.get('data') or {}
        self.calls.append((method, path, body, kwargs.get('params') or {}))
        if path == PREFIX + '/Messages.json' and method == 'POST':
            if self.unsubscribed:
                return response({'code': 21610, 'status': 400, 'message': 'private detail'}, 400)
            sid = 'SM' + uuid4().hex
            row = {
                'account_sid': ACCOUNT, 'sid': sid, 'from': body.get('From') or self.assigned or None,
                'to': body['To'], 'body': body.get('Body'), 'messaging_service_sid': body.get('MessagingServiceSid'),
                'direction': 'outbound-api', 'num_media': str(len(body.get('MediaUrl', []))),
                'status': 'scheduled' if 'SendAt' in body else 'queued' if 'From' in body else 'accepted',
            }
            self.sent[sid] = row
            if self.on_send:
                self.on_send(row)
            return response(row, 201)
        sid = path.rsplit('/', 1)[1].removesuffix('.json')
        if sid not in self.sent:
            return missing()
        if 'Status' in body:
            self.sent[sid].update(status=body['Status'])
        return response(self.sent[sid])


DOMAIN = 'DN' + uuid4().hex
CERT = 'CW' + uuid4().hex
DOMAIN_PATH = '/v1/LinkShortening/Domains/' + DOMAIN
ASSOCIATION = '/v1/LinkShortening/MessagingServices/' + SERVICE + '/Domain'
CONFIGURATION = '/v1/LinkShortening/MessagingService/' + SERVICE + '/DomainConfig'


class LinkHTTP(ServiceSendHTTP):
    def __init__(self):
        super().__init__()
        self.domain = DOMAIN
        self.associated = True
        self.config = {
            'domain_sid': DOMAIN, 'config_sid': 'ZK' + uuid4().hex,
            'fallback_url': 'https://shop.example.org/orders?secret=value',
            'callback_url': 'https://events.example.org/show?private=1',
            'continue_on_failure': False, 'disable_https': False,
        }
        # The published API example omits domain_sid.
        self.dns = {'is_valid': True, 'reason': ''}
        self.cert = {
            'domain_sid': DOMAIN, 'certificate_sid': CERT, 'domain_name': 'https://go.example.org',
            'date_expires': '2039-10-12T11:00:00Z', 'managed': False, 'requesting': False}
        self.legacy_sid = CERT
        self.managed = False
        self.uploaded = False
        self.other_domain = False

    def __call__(self, method, url, **kwargs):
        path = urlsplit(url).path
        if '/LinkShortening/' not in path:
            return super().__call__(method, url, **kwargs)
        body = kwargs.get('data') or {}
        self.calls.append((method, path, {k: v if k != 'TlsCert' else '[present]' for k, v in body.items()}, {}))
        if self.failure == path:
            return response({'code': 20403, 'message': 'denied'}, 403)
        if path == ASSOCIATION:
            return response({'domain_sid': self.domain, 'messaging_service_sid': SERVICE}) if self.associated else missing()
        if path == CONFIGURATION:
            if not self.associated:
                return missing()
            return response(dict(self.config, messaging_service_sid=SERVICE,
                                 domain_sid='DN' + '3' * 32 if self.other_domain else self.domain))
        if path == DOMAIN_PATH + '/Config':
            self.config.update(values(body))
            return response(self.config)
        if path == DOMAIN_PATH + '/ValidateDns':
            return response(self.dns)
        if path == DOMAIN_PATH + '/MessagingServices/' + SERVICE:
            if method == 'DELETE':
                self.associated = False
                return response(status=204)
            self.associated = True
            return response({'domain_sid': self.domain, 'messaging_service_sid': SERVICE}, 201)
        if path == DOMAIN_PATH + '/RequestManagedCert':
            self.managed = True
            return response({'domain_sid': self.domain, 'managed': True, 'requesting': True}, 201)
        if path == DOMAIN_PATH + '/Certificate':
            if method == 'DELETE':
                self.cert = None
                return response(status=204)
            if method == 'POST':
                self.uploaded = bool(body.get('TlsCert', '').startswith('-----BEGIN CERTIFICATE-----')
                                     and body.get('TlsCert', '').endswith('-----END PRIVATE KEY-----'))
                return response({'domain_sid': self.domain, 'cert_in_validation': {'status': 'pending'}}, 201)
            return response(dict(self.cert, certificate_sid=self.legacy_sid)) if self.cert else missing()
        if path == DOMAIN_PATH.replace('/v1/', '/v2/') + '/Certificate':
            return response(self.cert) if self.cert else missing()
        raise AssertionError((method, path))
