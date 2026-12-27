"""Private, versioned ElevenLabs operations shared by Odoo workflows."""
import base64
import binascii
import json
import math
import re
import time
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

import httpx
from odoo.exceptions import ValidationError

MAX_BYTES = 32 * 1024 * 1024
BASE = 'https://api.elevenlabs.io'


@lru_cache(maxsize=1)
def operations():
    return json.loads(Path(__file__).with_name('operations.json').read_text(encoding='utf-8'))


class ProviderError(ValidationError):
    """Do not propagate provider error bodies, headers, signed URLs or payloads."""

    def __init__(self, operation, status_code=None):
        self.status_code = status_code
        self.uncertain = status_code is None or status_code == 408 or status_code >= 500
        advice = {
            401: 'Check the API key.',
            402: 'Check the ElevenLabs subscription and available credits for this product.',
            403: 'Check your key permissions and plan.',
            404: 'Check the resource and workspace.',
            409: 'Refresh the remote resource before retrying.',
            422: 'Check required fields and model compatibility.',
            429: 'Check usage limits and retry later.',
        }
        # A key may work for agents and be denied for another product. Keep
        # diagnostics local even when a provider error includes account data.
        if status_code in (402, 403):
            spec = operations().get(operation, {})
            area, path = spec.get('area'), spec.get('path', '')
            if status_code == 403 and area in ('reception', 'reseller'):
                advice[403] = 'Check the Reception reseller API key and its workspace access.'
            elif status_code == 403 and area == 'support':
                advice[403] = 'Check Customer Support availability in this workspace and the API key permissions.'
            elif path.startswith('/v1/flows/text-to-speech'):
                advice[status_code] = 'Check the plan and key permissions for asynchronous speech generation.'
            elif status_code == 403 and path.startswith('/v1/studio/'):
                advice[403] = 'Check the Studio subscription and the API key permissions.'
        if operation == 'get_workspace_config':
            # A workspace may list campaigns before it has an outbound configuration.
            advice[404] = ('Outbound campaign settings were not found. '
                           'Check campaign setup and workspace access in ElevenLabs.')
        elif operation == 'get_agent_response_test_route':
            advice[404] = ('Check the test ID and workspace. If the test was archived, '
                           'replace it in the required tests and run the suite again.')
        elif operation == 'smb_update_product_stock':
            advice[409] = 'Stock changed. Read the product again before reviewing the new quantity.'
        code = f'HTTP {status_code}' if status_code else 'connection or response error'
        hint = 'Check the result in ElevenLabs before submitting again.' if self.uncertain else ''
        super().__init__(f'ElevenLabs {operation} ({code}). {advice.get(status_code, hint)}'.strip())


def _check(values, fields):
    """Validate HTTP parameters and first-level JSON/multipart fields."""
    if not isinstance(values, dict):
        raise ValidationError('Expected an object with named parameters.')
    if unknown := values.keys() - fields.keys():
        raise ValidationError('Unknown parameters: %s' % ', '.join(sorted(unknown)))
    for key, spec in fields.items():
        if key not in values:
            if spec.get('required'):
                raise ValidationError('Missing parameter: %s' % key)
            continue
        value = values[key]
        kind = {str: 'string', int: 'integer', float: 'number', dict: 'object',
                list: 'array', bool: 'boolean', type(None): 'null'}.get(type(value))
        kinds = spec['type'].split('|')
        if not (kind in kinds or 'any' in kinds or kind == 'integer' and 'number' in kinds
                or kind == 'object' and 'file' in kinds or kind == 'array' and 'files' in kinds):
            raise ValidationError(f'{key} requires {spec["type"]}.')
        if 'enum' in spec and value not in spec['enum'] or 'const' in spec and value != spec['const']:
            if value is None and 'null' in kinds:
                continue
            raise ValidationError('Unsupported value for %s.' % key)
        if kind == 'string' and 'pattern' in spec and not re.fullmatch(spec['pattern'], value):
            raise ValidationError('Invalid format for %s.' % key)
        if kind in ('integer', 'number'):
            if (not math.isfinite(value) or not spec.get('minimum', -math.inf) <= value <= spec.get('maximum', math.inf)
                    or value <= spec.get('exclusiveMinimum', -math.inf)
                    or value >= spec.get('exclusiveMaximum', math.inf)):
                raise ValidationError('Value out of range for %s.' % key)
        if kind in ('array', 'string', 'object'):
            size = {'array': 'Items', 'string': 'Length', 'object': 'Properties'}[kind]
            if not spec.get('min' + size, 0) <= len(value) <= spec.get('max' + size, math.inf):
                raise ValidationError('Invalid length for %s.' % key)


def _upload(item):
    if not isinstance(item, dict):
        raise ValidationError('Select a file to upload.')
    filename = item.get('filename')
    if not filename or not isinstance(filename, str) or any(c in filename for c in '\n\r/\\'):
        raise ValidationError('Invalid upload filename.')
    try:
        raw = base64.b64decode(item.get('data'), validate=True)
    except (TypeError, ValueError, binascii.Error):
        raise ValidationError('Invalid upload data.') from None
    if not raw or len(raw) > MAX_BYTES:
        raise ValidationError('Select a nonempty file up to 32 MiB.')
    return filename, raw


def _body(spec, body):
    if body is None and not spec.get('required'):
        return {}
    if 'body' not in spec:
        raise ValidationError('This operation accepts no body.')
    failures = []
    for form in spec['body']:
        try:
            _check(body, form)
        except ValidationError as error:
            failures.append(str(error))
            continue
        if not spec.get('multipart'):
            return {'json': body}
        files = []
        for field, value in body.items():
            if value is None:
                continue
            kinds = form[field]['type'].split('|')
            if 'file' in kinds or 'files' in kinds:
                for upload in value if 'files' in kinds else [value]:
                    files.append((field, _upload(upload)))
            else:
                for part in value if isinstance(value, list) else [value]:
                    files.append((field, (None, part if isinstance(part, str) else json.dumps(part))))
        return {'files': files}
    raise ValidationError(' / '.join(dict.fromkeys(failures)))


def prepare(operation, path=None, query=None, body=None, headers=None):
    spec = operations().get(operation)
    if not spec:
        raise ValidationError('Unknown ElevenLabs operation.')
    path = {} if path is None else path
    query = {} if query is None else query
    headers = {} if headers is None else headers
    for name, params in [('path', path), ('query', query), ('header', headers)]:
        _check(params, spec.get(name + '_params', {}))
    if any(not isinstance(value, str) or not value.isascii() or not value.isprintable()
           or not value.strip() or value != value.strip() for value in headers.values()):
        raise ValidationError('Invalid ElevenLabs header.')
    for value in path.values():
        if (not isinstance(value, str) or not value or not value.isprintable() or value.strip() != value or value in ('.', '..')
                or any(c in value for c in '/\\?#%\r\n') or len(value) > 512):
            raise ValidationError('Invalid resource identifier.')
    route = spec['path'].format(**{k: quote(v, safe='') for k, v in path.items()})
    return spec['method'], BASE + route, {
        'params': {key: value for key, value in query.items() if value is not None},
        'headers': dict(headers),
        **_body(spec, body),
    }


class Client:
    def __init__(self, key):
        self._key = key.strip() if key else ''
        if not self._key or not self._key.isascii() or any(c.isspace() for c in self._key):
            raise ValidationError('Set a valid ElevenLabs API key.')

    def stream(self, operation, path=None, query=None, body=None, headers=None, *, timeout=None):
        """Yield raw bytes. Retry safe reads only, never restart an open stream.

        A caller answering a provider webhook passes its own limit in seconds.
        It applies to each read, and connecting gets half of it.
        """
        limit = httpx.Timeout(timeout, connect=timeout / 2) if timeout else httpx.Timeout(90, connect=8)
        method, url, kwargs = prepare(operation, path, query, body, headers)
        kwargs['headers']['xi-api-key'] = self._key
        for attempt in range(2):
            started = False
            try:
                with httpx.stream(method, url, **kwargs, timeout=limit, follow_redirects=False) as response:
                    if response.is_success:
                        for chunk in response.iter_bytes():
                            started = True
                            yield chunk
                        return
                    if method != 'GET' or attempt or response.status_code not in (429, 502, 503, 504):
                        raise ProviderError(operation, response.status_code)
                    seconds = response.headers.get('retry-after', '1')
                    if not seconds.isdigit() or len(seconds) > 2 or int(seconds) > 3:
                        raise ProviderError(operation, response.status_code)
                    time.sleep(int(seconds))
            except httpx.HTTPError:
                if method != 'GET' or attempt or started:
                    raise ProviderError(operation) from None

    def request(self, operation, path=None, query=None, body=None, headers=None, *, binary=False, timeout=None):
        result = bytearray()
        for chunk in self.stream(operation, path, query, body, headers, timeout=timeout):
            if len(result) + len(chunk) > MAX_BYTES:
                if operations()[operation]['method'] != 'GET':
                    raise ProviderError(operation)
                raise ValidationError('The response exceeds 32 MiB. Use streaming or a smaller page.')
            result.extend(chunk)
        if binary:
            return bytes(result)
        if not result:
            return {}
        try:
            if operations()[operation].get('response') == 'application/x-ndjson':
                return [json.loads(line) for line in result.splitlines() if line.strip()]
            return json.loads(result)
        except (ValueError, UnicodeError):
            raise ProviderError(operation) from None

    def pages(self, operation, key, *, path=None, query=None, cursor='cursor', token='next_cursor'):
        """Missing or repeated cursors must not turn a partial import into a deletion."""
        if operations()[operation]['method'] != 'GET':
            raise ValidationError('Only read operations support automatic pagination.')
        params = dict(query or {})
        seen = set()
        while True:
            result = self.request(operation, path, query=params)
            if not isinstance(result, dict) or not isinstance(result.get(key), list):
                raise ProviderError(operation)
            yield from result[key]
            next_cursor = result.get(token)
            if not result.get('has_more', bool(next_cursor)):
                return
            if not next_cursor or next_cursor in seen:
                raise ValidationError('ElevenLabs did not return a new page cursor.')
            params[cursor] = next_cursor
            seen.add(next_cursor)
