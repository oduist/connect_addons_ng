"""Fixed Voice configuration resources, including documented SDK gaps."""

import json
import re
import time

from odoo.exceptions import UserError, ValidationError

from .twilio_api import JsonPayload, refused, request, require_us1, revision

MODEL = 'connect.twilio.recording.configuration'
ADMIN = 'connect.group_admin'
KINDS = [('Recording', 'Recording'), ('Account', 'Recording account default'),
         ('Transcription', 'Transcription'), ('Redaction', 'Redaction'), ('Client', 'Client notifications (beta)')]
PREFIXES = {'Recording': 'voice_recordingconfiguration_', 'Client': 'voice_clientconfiguration_',
            'Transcription': 'voice_transcriptionconfiguration_', 'Redaction': 'redaction_configuration_'}
RED_URL = 'https://api.twilio.com/v1/RedactionConfigurations'
VOICE_URL = 'https://voice.twilio.com/v2/Configurations/'


def identifier(value, kind):
    return isinstance(value, str) and bool(re.fullmatch(PREFIXES[kind] + r'[a-zA-Z0-9]{1,100}', value))


def voice_client(env):
    require_us1(env, 'Voice configuration and processing')
    client = env['connect.settings'].sudo().get_client()
    client.edge = client.region = None
    return client


def fixed_request(client, method, url, *, params=None, body=None, version=None, expected=200, missing=False):
    """Call a documented endpoint without a generated resource. No server-provided URL."""
    headers = {'Accept': 'application/json'}
    if body is not None:
        headers['Content-Type'] = 'application/json'
    if version:
        headers['If-Match'] = '"%d"' % version
    reply = request('voice configuration', client.request, method=method, uri=url,
                    params=params, data=body, headers=headers)
    if expected == 204 and reply.status_code == expected:
        return True
    if reply.status_code == 412:
        error = UserError('This configuration has changed in Twilio. Reload it before proceeding.')
        error.twilio_rejection = '412'
        raise error
    data = None
    try:
        data = json.loads(reply.text)
        if isinstance(data, dict):
            if reply.status_code == expected:
                return data
            if missing and reply.status_code == 404 and str(data.get('code')) == '20404':
                return None
    except (TypeError, ValueError):
        pass
    error = UserError('Twilio did not confirm the requested resource (HTTP %s).' % reply.status_code)
    if refused(reply.status_code):
        code = str(data.get('code')) if isinstance(data, dict) else ''
        error.twilio_rejection = code if code.isdecimal() else str(reply.status_code)
    raise error


def _redaction(row, account, expected_id):
    if (not isinstance(row, dict) or row.get('accountId') != account
            or not identifier(row.get('id'), 'Redaction') or expected_id and row['id'] != expected_id
            or type(row.get('version')) is not int or row['version'] < 1
            or not isinstance(row.get('displayName'), str)
            or not all(isinstance(row.get(k), list) and all(isinstance(i, str) for i in row[k])
                       for k in ('fields', 'categories'))):
        raise UserError('Unexpected redaction configuration or version.')
    return {k: row[k] for k in ('id', 'displayName', 'version', 'description', 'fields', 'categories')
            if k in row}


def checked(row, kind, account, expected_id=None):
    if row is None:
        return None
    if kind == 'Redaction':
        return _redaction(row, account, expected_id)
    values = row if isinstance(row, dict) else vars(row)
    data = values.get('configuration')
    if (values.get('account_sid') != account or not isinstance(data, dict)
            or data.get('configurationType') != ('Recording' if kind == 'Account' else kind)
            or kind != 'Account' and not identifier(values.get('id'), kind)
            or expected_id and values.get('id') != expected_id):
        raise UserError('Twilio returned a different configuration, account or type.')
    return {k: values.get(k) for k in ('id', 'unique_name', 'description', 'configuration')}


def catalog(client, account, kind):
    """Use only the original endpoint and a bounded page token."""
    red = kind == 'Redaction'
    if kind not in PREFIXES:
        raise ValidationError('The account has a single recording default. Use Refresh.')
    url = RED_URL if red else VOICE_URL + kind
    params, seen, rows = {'pageSize': 50}, set(), []
    deadline = time.monotonic() + 30
    for _ in range(20):
        data = fixed_request(client, 'GET', url, params=params)
        page = data.get('items' if red else 'content')
        meta = data.get('meta')
        if not isinstance(page, list) or not isinstance(meta, dict) or len(page) > 50:
            raise UserError('Invalid Voice configuration page.')
        for item in page:
            row = checked(item, kind, account)
            if not row:
                raise UserError('Empty configuration entry.')
            rows.append((row.get('displayName') or row.get('unique_name') or '', row['id']))
        token = meta.get('nextToken' if red else 'next_token') or meta.get('nextToken')
        if not token:
            return rows
        if not isinstance(token, str) or token in seen or len(token) > 2048 or time.monotonic() >= deadline:
            break
        seen.add(token)
        params = dict(params, pageToken=token)
    raise UserError('The Voice configuration list is incomplete. Fetch one profile by ID.')


class Resource:
    def __init__(self, client, account, kind, key=None):
        self.client, self.account, self.kind, self.key = client, account, kind, key
        if kind != 'Account' and key and not identifier(key, kind):
            if kind == 'Redaction' or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,127}', key) or key == 'Default':
                raise ValidationError('Invalid Voice configuration identifier or unique name.')
        v2 = client.voice.v2
        if kind == 'Recording':
            self.resource = v2.recording(key) if key else v2.recording
            self.arg = 'voice_v2_configuration_recording_request'
        elif kind == 'Transcription':
            self.resource = v2.transcription(key) if key else v2.transcription
            self.arg = 'voice_v2_configuration_transcription_request'
        elif kind == 'Client':
            self.resource = v2.type('Client', key) if key else v2.configurations('Client')
            self.arg = 'voice_v2_configuration_request'
        elif kind == 'Account':
            self.resource = v2.recording_account_default_configuration()
            self.arg = 'voice_v2_account_default_configuration_recording_request'
        elif kind != 'Redaction':
            raise ValidationError('Unsupported configuration type.')

    def fetch(self, *, missing=False):
        if self.kind != 'Account' and not self.key:
            raise ValidationError('Enter the remote ID or unique name.')
        if self.kind == 'Redaction':
            row = fixed_request(self.client, 'GET', RED_URL + '/' + self.key, missing=missing)
        else:
            row = request('Voice configuration lookup', self.resource.fetch, allow_missing=missing)
        by_id = self.kind != 'Account' and identifier(self.key, self.kind)
        result = checked(row, self.kind, self.account, self.key if by_id else None)
        if result and self.kind != 'Account' and not by_id and result['unique_name'] != self.key:
            raise UserError('Twilio returned a different configuration name.')
        return result

    def submit(self, op, body, current):
        if self.kind == 'Redaction':
            method = {'create': 'POST', 'update': 'PUT', 'patch': 'PATCH', 'delete': 'DELETE'}[op]
            url = RED_URL if op == 'create' else RED_URL + '/' + self.key
            row = fixed_request(self.client, method, url, body=body or None,
                                version=current['version'] if current else None,
                                expected={'create': 201, 'delete': 204}.get(op, 200))
        elif op == 'create' and self.kind in ('Recording', 'Transcription'):
            # SDK 9.14.1 dereferences an unset id_or_unique_name AFTER a
            # successful POST. Parse the 201 via the same client, never retry it.
            row = fixed_request(self.client, 'POST', VOICE_URL + self.kind, body=body, expected=201)
        elif op == 'delete':
            row = request('Voice configuration removal', self.resource.delete)
        else:
            method = self.resource.create if op == 'create' else self.resource.update
            row = request('Voice configuration publication', method, **{self.arg: JsonPayload(body)})
        if op == 'delete':
            if row is not True:
                raise UserError('Unconfirmed configuration removal.')
            return {'removed': True}
        result = checked(row, self.kind, self.account, self.key if op != 'create' else None)
        if not result:
            raise UserError('Twilio did not return the saved configuration.')
        return result


def client_default(client, account):
    row = request('Client default', client.voice.v2.configurations('Client').default.fetch, allow_missing=True)
    return checked(row, 'Client', account)


def change_client_default(client, account, key):
    if key:
        result = request('Client default change', client.voice.v2.configurations('Client').default.create_with_http_info,
                         default_configuration_request=JsonPayload(configuration_id=key))
        if result.status_code != 204:
            raise UserError('No confirmation of the Client default change.')
    else:
        fixed_request(client, 'DELETE', VOICE_URL + 'Client/Default', expected=204)
    try:
        current = client_default(client, account)
    except UserError:
        # The change was accepted. A refused readback must not look like a refused change.
        raise UserError('Check the current Client default on Twilio.') from None
    if (current or {}).get('id') != key:
        raise UserError('Check the current Client default on Twilio.')
    return current or {}


def fingerprint(data):
    return revision(data or {})
