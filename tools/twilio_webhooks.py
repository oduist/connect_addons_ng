"""Catalog and verify inbound Twilio POSTs, independently of outbound SDK traffic."""

import ast
from collections import defaultdict
import csv
from functools import lru_cache
import json
from pathlib import Path
import re


PREFIX = '/twilio/webhook/'
STATIC = (
    'domain', 'callstatus', 'usage', 'streams/<int:stream_id>', 'live/<int:session_id>', 'voice_message', 'link_event', 'batch_transcription', 'amd', 'callflow/<int:flow_id>/manager',
    'number', 'outgoing_callerid', 'callflow/<int:flow_id>/gather', 'vm_recordingstatus',
    'recordingstatus', 'callaction', 'twiml/<int:twiml_id>', 'message', 'message_status',
)
# The HTTP router allows arbitrary strings. Only the actions explicitly
# dispatched by the controller belong in the supported surface.
ACTIONS = {
    'conference/<int:room_id>/<string:action>': ('event', 'recording'),
    'conference/<int:room_id>/<string:action>/<int:leg_id>': ('leg',),
    '<string:model_name>/call_action/<int:record_id>': ('connect.user', 'connect.twilio.callflow', 'connect.callflow'),
    'queue/<int:queue_id>/<string:action>': ('render_wait_app', 'on_action'),
    'queue/<int:queue_id>/<string:action>/<int:entry_id>': ('answer', 'leg_status', 'bridge', 'digit', 'redirect'),
}
COLUMNS = ['method', 'path', 'payload', 'handler', 'signed_success', 'unsigned_403', 'foreign_account_403', 'bad_signature_403',
           'http_statuses']
GUARD = 'tests/test_webhook_routes.py:TestWebhookRoutes.test_require_signature_and_account_on_every_route'
WRONG_KEY = 'tests/test_webhook_routes.py:TestWebhookRoutes.test_reject_incorrect_signature_on_every_route'
ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / 'specs/plans/2026-12-22-twilio-webhooks.csv'


def expanded(pattern):
    if pattern in ACTIONS:
        return [re.sub('<string:[a-z_]+>', word, pattern) for word in ACTIONS[pattern]]
    if pattern not in STATIC:
        raise ValueError(f'Uncatalogued Twilio route: {pattern}')
    return [pattern]


@lru_cache(maxsize=1)
def matchers():
    return [(re.compile('[0-9]+'.join(map(re.escape, re.split('<int:[a-z_]+>', PREFIX + path)))), path)
            for pattern in (*STATIC, *ACTIONS) for path in expanded(pattern)]


def identify(path):
    """Only return allowlisted, symbolic paths. Never emit a URL supplied by the test."""
    return next((template for regex, template in matchers() if regex.fullmatch(path)), None)


def handlers():
    catalog = {}
    for file in sorted((ROOT / 'connect_twilio/controllers').glob('*.py')):
        for cls in ast.parse(file.read_text(encoding='utf-8')).body:
            if not isinstance(cls, ast.ClassDef):
                continue
            for method in cls.body:
                if not isinstance(method, ast.FunctionDef):
                    continue
                for dec in method.decorator_list:
                    if not (isinstance(dec, ast.Call) and dec.args
                            and (getattr(dec.func, 'id', '') or getattr(dec.func, 'attr', '')) == 'route'):
                        continue
                    urls = ast.literal_eval(dec.args[0])
                    for url in ([urls] if isinstance(urls, str) else urls):
                        if not url.startswith(PREFIX):
                            continue
                        expected = {'methods': ['POST'], 'auth': 'public', 'type': 'http', 'csrf': False}
                        if {k.arg: ast.literal_eval(k.value) for k in dec.keywords if k.arg in expected} != expected:
                            raise ValueError(f'Review webhook properties: {url}')
                        for key in expanded(url[len(PREFIX):]):
                            if key in catalog:
                                raise ValueError(f'Duplicate webhook: {key}')
                            catalog[key] = f'controllers/{file.name}:{cls.name}.{method.name}'
    if catalog.keys() != {path for _, path in matchers()}:
        raise ValueError('Webhook catalog and Odoo routes differ')
    return catalog


def from_log(log):
    successes, checks, statuses = defaultdict(set), defaultdict(set), defaultdict(set)
    catalog = handlers()
    with log.open(encoding='utf-8') as stream:
        for line in stream:
            if not line.startswith('TWILIO_HOOK '):
                continue
            path, test, signed, status = json.loads(line.split(' ', 1)[1])
            if path not in catalog or type(signed) is not bool or type(status) is not int or not 200 <= status < 600:
                raise ValueError('Bad webhook observation')
            statuses[path].add(str(status))
            if test in (GUARD, WRONG_KEY):
                if status != 403 or (test == WRONG_KEY and not signed):
                    raise ValueError(f'Webhook failed identity check: {path}')
                checks[path].add((test, signed))
            elif signed and 200 <= status < 300:
                successes[path].add(test)
    rows = []
    for path in sorted(catalog):
        if not successes[path] or checks[path] != {(GUARD, True), (GUARD, False), (WRONG_KEY, True)}:
            raise ValueError(f'Missing signed success or identity checks: {path}')
        rows.append(['POST', PREFIX + path, 'json' if path in ('voice_message', 'link_event', 'batch_transcription', 'streams/<int:stream_id>') else 'form',
                     catalog[path], ' '.join(sorted(successes[path])), GUARD, GUARD, WRONG_KEY,
                     ' '.join(sorted(statuses[path]))])
    return rows


def verify(symbols, log=None, update=False):
    catalog = handlers()
    if log:
        rows = from_log(log)
    if not update:
        with EVIDENCE.open(encoding='utf-8', newline='') as stream:
            data = csv.reader(stream)
            if next(data, None) != COLUMNS:
                raise ValueError('Invalid webhook evidence header')
            saved = list(data)
        if log and saved != rows:
            raise ValueError('Webhook trace differs from saved evidence')
        rows = saved
    if len(rows) != len(catalog):
        raise ValueError('Incomplete webhook evidence')
    for key, row in zip(sorted(catalog), rows):
        method, url, kind, handler, tests, unsigned, foreign, bad_key, statuses = row
        if (method != 'POST' or url != PREFIX + key or handler != catalog[key]
                or kind != ('json' if key in ('voice_message', 'link_event', 'batch_transcription', 'streams/<int:stream_id>') else 'form')
                or not tests.split() or unsigned != GUARD or foreign != GUARD or bad_key != WRONG_KEY
                or '403' not in statuses.split()
                or not any(re.fullmatch('2[0-9]{2}', s) for s in statuses.split())
                or not all(re.fullmatch('[2-5][0-9]{2}', s) for s in statuses.split())):
            raise ValueError(f'Invalid webhook evidence: {key}')
        for ref in tests.split() + [GUARD, WRONG_KEY]:
            if not re.fullmatch(r'tests/test_\w+\.py:\w+\.test_\w+', ref):
                raise ValueError(f'Invalid webhook test reference for {key}')
            path, name = ref.split(':')
            if name not in symbols(path):
                raise ValueError(f'Unknown webhook test: {ref}')
    if update:
        if not log:
            raise ValueError('Updating webhook evidence requires an Odoo trace')
        with EVIDENCE.open('w', encoding='utf-8', newline='') as stream:
            writer = csv.writer(stream, lineterminator='\n')
            writer.writerow(COLUMNS)
            writer.writerows(rows)
    print(f'Webhooks: {len(rows)} signed POST paths, {len(set(catalog.values()))} handlers, '
          'unsigned, bad signature and foreign account rejected on each')
