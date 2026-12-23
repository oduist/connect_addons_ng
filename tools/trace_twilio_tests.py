#!/usr/bin/env python3
"""Run the Odoo tests with a passive SDK trace. Use a disposable database.

Emit symbolic references, field names, HTTP status codes and the SDK version only.
Never log URLs, resource identifiers, values, headers, arguments or response data.
This script is not imported by the addon.
"""

import ast
import csv
from functools import lru_cache
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

import twilio_webhooks
import twilio_twiml


BASELINE = Path(__file__).resolve().parents[1] / 'specs/plans/2026-12-22-twilio-api.csv'


def endpoints():
    index = {}
    with BASELINE.open(encoding='utf-8-sig', newline='') as stream:
        rows = csv.reader(stream)
        next(rows)
        for row in rows:
            spec, operation, method, host, path = row[3:8]
            parts = re.split(r'\{[^{}]+\}', path)
            pattern = re.compile('[^/]+'.join(map(re.escape, parts)))
            index.setdefault((method, host), []).append((pattern, sum(map(len, parts)), spec, operation))
    return index


@lru_cache(maxsize=None)
def methods(filename):
    """Use the outer method for wrappers, nested callbacks and SDK lambdas."""
    tree = ast.parse(Path(filename).read_text(encoding='utf-8'))
    for_class = [(node.name + '.', node) for node in tree.body if isinstance(node, ast.ClassDef)]
    return [(node.lineno, node.end_lineno, prefix + node.name)
            for prefix, container in [('', tree), *for_class] for node in container.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]


def locations(frame):
    source = test = None
    while frame and not (source and test):
        filename = frame.f_code.co_filename
        if '/connect_twilio/' in filename:
            name = Path(filename)
            directory = name.parent.name
            if directory in ('models', 'controllers', 'wizard', 'tests') and name.stem != 'twilio_api':
                symbol = next((name for start, end, name in methods(filename)
                               if start <= frame.f_lineno <= end), None)
                if symbol:
                    reference = f'{directory}/{name.name}:{symbol}'
                    if directory == 'tests':
                        if not test and symbol.split('.')[-1].startswith('test_'):
                            test = reference
                    elif not source:
                        source = reference
        frame = frame.f_back
    return source, test


def identifiers(mapping):
    if not isinstance(mapping, dict):
        return []
    return sorted(key for key, value in mapping.items() if value is not None
                  and re.fullmatch(r'[A-Za-z][A-Za-z0-9._-]{0,80}[<>]?', key))


def main():
    if '--stop-after-init' not in sys.argv or not any(arg.split('=')[0] == '--test-tags' for arg in sys.argv):
        sys.exit('Run on a test database with --stop-after-init --test-tags /connect_twilio,/connect_twilio_crm')
    import odoo.cli
    from requests.sessions import Session
    from twilio import __version__
    from twilio.base.client_base import ClientBase
    from twilio.twiml import TwiML

    print('TWILIO_SDK', __version__, flush=True)
    index = endpoints()
    original = ClientBase.request
    send = Session.send

    def offline(session, request, **kwargs):
        host = (urlsplit(request.url).hostname or '').rstrip('.')
        if host == 'twilio.com' or host.endswith(('.twilio.com', '.twiliocdn.com')):
            raise AssertionError('The Twilio audit needs mocked HTTP responses.')
        result = send(session, request, **kwargs)
        if host in ('127.0.0.1', 'localhost', '::1') and request.method == 'POST':
            template = twilio_webhooks.identify(urlsplit(request.url).path)
            if template:
                _, test = locations(sys._getframe().f_back)
                if test:
                    signed = bool(request.headers.get('X-Twilio-Signature'))
                    print('TWILIO_HOOK', json.dumps([template, test, signed, result.status_code]), flush=True)
        return result

    def trace(client, method, uri, *args, **kwargs):
        result = original(client, method, uri, *args, **kwargs)
        if not isinstance(result.status_code, int) or not 200 <= result.status_code < 600:
            return result
        location = urlsplit(uri)
        # Client default removal is in the docs but has no operation in
        # this schema. It is not a deletion of a profile named Default.
        if method == 'DELETE' and location.path == '/v2/Configurations/Client/Default':
            return result
        # A concrete Recording route must win over the generic {Type} alias.
        matches = sorted(((length, spec, op) for pattern, length, spec, op
                          in index.get((method, location.hostname), []) if pattern.fullmatch(location.path)),
                         reverse=True)
        if len(matches) > 1 and matches[0][0] == matches[1][0]:
            print('TWILIO_AMBIGUOUS', flush=True)
            return result
        if matches:
            source, test = locations(sys._getframe().f_back)
            if source and test:
                fields = identifiers(kwargs.get('data'))
                query = identifiers(kwargs.get('params'))
                row = [*matches[0][1:], source, test, fields, query, result.status_code]
                print('TWILIO_TEST', json.dumps(row), flush=True)
        return result

    catalog = twilio_twiml.sdk_catalog()
    if twilio_twiml.catalog_id(catalog) != twilio_twiml.CATALOG_ID:
        sys.exit('Review the installed TwiML builder catalog before collecting evidence')
    for key, (method, fields) in sorted(catalog.items()):
        print('TWILIO_XML_SCHEMA', json.dumps([*key, method, fields]), flush=True)
    serialize = TwiML.to_xml
    TwiML.to_xml = twilio_twiml.observe(catalog, serialize, locations)
    ClientBase.request = trace
    Session.send = offline
    try:
        odoo.cli.main()
    finally:
        TwiML.to_xml = serialize
        ClientBase.request = original
        Session.send = send


if __name__ == '__main__':
    main()
