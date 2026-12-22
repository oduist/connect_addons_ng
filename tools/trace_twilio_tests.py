#!/usr/bin/env python3
"""Run the Odoo tests with a passive SDK trace. Use a disposable database.

Only the five symbolic parts consumed by check_twilio_coverage.py are emitted.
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
            index.setdefault((method, host), []).append((pattern, spec, operation))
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


def main():
    if '--stop-after-init' not in sys.argv or not any(arg.split('=')[0] == '--test-tags' for arg in sys.argv):
        sys.exit('Run on a test database with --stop-after-init --test-tags /connect_twilio,/connect_twilio_crm')
    import odoo.cli
    from requests.sessions import Session
    from twilio.base.client_base import ClientBase

    index = endpoints()
    original = ClientBase.request
    send = Session.send

    def offline(session, request, **kwargs):
        host = (urlsplit(request.url).hostname or '').rstrip('.')
        if host == 'twilio.com' or host.endswith(('.twilio.com', '.twiliocdn.com')):
            raise AssertionError('The Twilio audit needs mocked HTTP responses.')
        return send(session, request, **kwargs)

    def trace(client, method, uri, *args, **kwargs):
        result = original(client, method, uri, *args, **kwargs)
        if not isinstance(result.status_code, int) or not 200 <= result.status_code < 300:
            return result
        location = urlsplit(uri)
        matches = [(spec, op) for pattern, spec, op in index.get((method, location.hostname), [])
                   if pattern.fullmatch(location.path)]
        if len(matches) > 1:
            raise AssertionError('Ambiguous Twilio operation in baseline')
        if matches:
            source, test = locations(sys._getframe().f_back)
            if source and test:
                data = kwargs.get('data')
                fields = sorted(key for key, value in data.items() if value is not None
                                and re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*', key)) if isinstance(data, dict) else []
                print('TWILIO_TEST', json.dumps([*matches[0], source, test, fields]), flush=True)
        return result

    ClientBase.request = trace
    Session.send = offline
    try:
        odoo.cli.main()
    finally:
        ClientBase.request = original
        Session.send = send


if __name__ == '__main__':
    main()
