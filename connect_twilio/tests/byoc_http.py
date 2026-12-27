"""Stateful local BYOC transport. The SDK serializes every request."""

import re
from urllib.parse import urlsplit
from uuid import uuid4

from .common import response


def key(prefix):
    return prefix + uuid4().hex


def attr(key):
    return re.sub(r'([A-Z])', r'_\1', key).lower().lstrip('_')


class CarrierHTTP:
    def __init__(self, account):
        self.account = account
        self.domain_path = '/2010-04-01/Accounts/' + account + '/SIP/Domains'
        self.tables = {
            'ConnectionPolicies': ('NY', {}), 'ByocTrunks': ('BY', {}), 'Targets': ('NE', {}),
            'IpRecords': ('IL', {}), 'SourceIpMappings': ('IB', {}), 'Domains': ('SD', {})}
        self.calls = []
        self.timeout = self.reject_page = False
        self.reject = None

    def rows(self, collection):
        return self.tables[collection][1]

    @property
    def changes(self):
        return [r for r in self.calls if r[0] != 'GET']

    def seed(self, collection, **values):
        sid = key(self.tables[collection][0])
        row = dict(values, sid=sid)
        if collection != 'SourceIpMappings':
            row['account_sid'] = self.account
        self.rows(collection)[sid] = row
        return sid

    def seed_trunk(self):
        policy = self.seed('ConnectionPolicies', friendly_name='Global route')
        child = self.seed('Targets', friendly_name='SBC 1', target='sip:gateway.example.org:5061;transport=tls',
                          priority=10, weight=50, enabled=True, connection_policy_sid=policy)
        trunk = self.seed('ByocTrunks', friendly_name='North', connection_policy_sid=policy,
                          voice_url='https://old.example.org/path?hidden=secret', voice_method='POST',
                          status_callback_url='https://old.example.org/status', cnam_lookup_enabled=False)
        return policy, child, trunk

    def __call__(self, method, url, **kwargs):
        path = urlsplit(url).path
        data = kwargs.get('data') or {}
        self.calls.append((method, path, data))
        parts = path.removesuffix('.json').split('/')
        parent = None
        if path.startswith(self.domain_path):
            if '/Auth/' in path:
                return response({'contents': []})
            kind, sid = 'Domains', None if parts[-1] == 'Domains' else parts[-1]
        elif '/Targets' in path:
            kind, parent = 'Targets', parts[3]
            sid = None if parts[-1] == 'Targets' else parts[-1]
        else:
            kind, sid = parts[2], parts[3] if len(parts) == 4 else None
        rows = self.rows(kind)
        if sid and sid not in rows:
            return response({'code': 20404, 'message': 'missing'}, 404)
        if method != 'GET' and self.reject:
            return response({'code': self.reject[1], 'message': 'secret'}, self.reject[0])
        if method == 'GET':
            if sid:
                return response(rows[sid])
            items = [row for row in rows.values() if not parent or row.get('connection_policy_sid') == parent]
            first = not (kwargs.get('params') or {}).get('PageToken')
            if not first and self.reject_page:
                return response({'code': 20429, 'message': 'secret'}, 429)
            batch = items[:len(items) // 2] if first else items[len(items) // 2:]
            key = attr(kind)
            pointer = '?Page=1&PageToken=more'
            if kind == 'Domains':
                return response({key: batch, 'next_page_uri': path + pointer if first else None})
            return response({key: batch, 'meta': {'key': key, 'next_page_url': url + pointer if first else None}})
        if method == 'DELETE':
            del rows[sid]
            return response(None, 204)
        if method != 'POST':
            raise AssertionError('Unexpected HTTP operation')
        status = 200 if sid else 201
        if not sid:
            sid = self.seed(kind)
        item = rows[sid]
        if parent:
            item['connection_policy_sid'] = parent
        for name, value in data.items():
            field = attr(name)
            if field in ('secure', 'sip_registration', 'cnam_lookup_enabled', 'enabled'):
                value = str(value).lower() == 'true'
            elif field in ('priority', 'weight', 'cidr_prefix_length'):
                value = int(value)
            item[field] = value
        if self.timeout:
            raise TimeoutError('secret')
        return response(item, status)
