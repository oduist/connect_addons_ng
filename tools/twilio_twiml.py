"""Audit TwiML assembled by Twilio Python builders in Odoo tests.

These are builder edges, not a GA availability list. Never emit response
contents, XML text or attribute values, including for unexpected elements.
"""

import csv
from collections import defaultdict
import hashlib
import inspect
import json
from pathlib import Path
import re
import sys

EVIDENCE = Path(__file__).resolve().parents[1] / 'specs/plans/2026-12-22-twilio-twiml.csv'
COLUMNS = ('product', 'parent', 'element', 'builder', 'attributes', 'observed', 'sources', 'tests')
# XML names and explicit builder arguments of Twilio Python 9.14.1.
CATALOG_ID = '1d5a72c629b333139432f59f018180aedf54672df0580a82875e0dda3a3d850f'


def sdk_catalog():
    """Exercise local builders with inert placeholders to discover their XML spellings."""
    from twilio.twiml import TwiML, messaging_response, voice_response

    def arguments(callable_):
        return {arg.name: 'x' for arg in inspect.signature(callable_).parameters.values()
                if arg.kind == arg.POSITIONAL_OR_KEYWORD}

    graph = {}
    for family, module, root in (('Voice', voice_response, voice_response.VoiceResponse),
                                 ('Messaging', messaging_response, messaging_response.MessagingResponse)):
        graph[(family, '', 'Response')] = root.__name__, ()
        for cls in vars(module).values():
            if not inspect.isclass(cls) or not issubclass(cls, TwiML) or cls.__module__ != module.__name__:
                continue
            for name, function in vars(cls).items():
                if name.startswith('_') or not inspect.isfunction(function):
                    continue
                parent = cls(**arguments(cls))
                build = getattr(parent, name)
                build(**arguments(build))
                child, = parent.verbs
                if child.name == 'Room':
                    continue  # Video is outside the agreed scope.
                key = family, parent.name, child.name
                if key in graph:
                    raise ValueError(f'Ambiguous TwiML builder {key}')
                graph[key] = f'{cls.__name__}.{name}', tuple(sorted(child.attrs))
    return graph


def catalog_id(catalog):
    names = [[*key, method, fields] for key, (method, fields) in sorted(catalog.items())]
    return hashlib.sha256(json.dumps(names, separators=(',', ':')).encode()).hexdigest()


def observe(catalog, original, locations):
    """Trace successful SDK serialization only when production and test frames overlap."""
    from twilio.twiml.messaging_response import MessagingResponse
    from twilio.twiml.voice_response import VoiceResponse

    def serialize(node, *args, **kwargs):
        result = original(node, *args, **kwargs)
        if not isinstance(node, (VoiceResponse, MessagingResponse)):
            return result
        source, test = locations(sys._getframe().f_back)
        if not source or not test:
            return result
        family = 'Voice' if isinstance(node, VoiceResponse) else 'Messaging'
        pending = [('', node)]
        while pending:
            parent, item = pending.pop()
            key = family, parent, item.name
            attrs = sorted(item.attrs)
            if key not in catalog or set(attrs) - set(catalog[key][1]):
                print('TWILIO_XML_UNKNOWN', json.dumps([source, test]), flush=True)
                break
            print('TWILIO_XML', json.dumps([*key, attrs, source, test]), flush=True)
            pending.extend((item.name, child) for child in item.verbs if not isinstance(child, str))
        return result

    return serialize


def collect(log):
    catalog = {}
    seen = defaultdict(lambda: (set(), set(), set()))
    with log.open(encoding='utf-8') as stream:
        for line in stream:
            if line.startswith('TWILIO_XML_UNKNOWN '):
                raise ValueError(f'Unrecognized TwiML builder or attribute at {line.split(" ", 1)[1].strip()}')
            if line.startswith('TWILIO_XML_SCHEMA '):
                product, parent, child, method, fields = json.loads(line.split(' ', 1)[1])
                key = product, parent, child
                if key in catalog:
                    raise ValueError('Expected only one SDK TwiML catalog')
                catalog[key] = method, fields
            if line.startswith('TWILIO_XML '):
                product, parent, child, fields, source, test = json.loads(line.split(' ', 1)[1])
                attrs, sources, tests = seen[product, parent, child]
                attrs.update(fields)
                sources.add(source)
                tests.add(test)
    if catalog_id(catalog) != CATALOG_ID or seen.keys() - catalog.keys():
        raise ValueError('Missing or changed TwiML builder catalog')
    rows = []
    for key, (method, fields) in sorted(catalog.items()):
        attrs, sources, tests = seen[key]
        rows.append([*key, method, ' '.join(fields), ' '.join(sorted(attrs)),
                     ' | '.join(sorted(sources)), ' | '.join(sorted(tests))])
    return rows


def validate(rows, symbols):
    graph = {}
    used = {}
    for family, parent, child, method, fields, attrs, sources, tests in rows:
        key = family, parent, child
        if key in graph or set(attrs.split()) - set(fields.split()) or bool(sources) != bool(tests) or attrs and not tests:
            raise ValueError(f'Inconsistent TwiML evidence for {key}')
        graph[key] = method, fields.split()
        if not tests:
            continue
        for items, testing in ((sources, False), (tests, True)):
            for reference in items.split(' | '):
                directory = 'tests' if testing else '(?:models|controllers|wizard)'
                if not re.fullmatch(directory + r'/[a-zA-Z0-9_]+\.py:[\w.]+', reference):
                    raise ValueError(f'Invalid TwiML reference for {key}')
                file, symbol = reference.split(':')
                if symbol not in symbols(file) or (testing and not symbol.split('.')[-1].startswith('test_')):
                    raise ValueError(f'Missing TwiML reference for {key}: {reference}')
        used[key] = set(attrs.split())
    if catalog_id(graph) != CATALOG_ID:
        raise ValueError('The TwiML builder snapshot differs from the accepted SDK')
    for family in ('Voice', 'Messaging'):
        if (family, '', 'Response') not in used:
            raise ValueError(f'Missing {family} response evidence')
    return used


def verify(symbols, log=None, update=False):
    saved = []
    if EVIDENCE.exists():
        with EVIDENCE.open(encoding='utf-8', newline='') as stream:
            header, *saved = csv.reader(stream)
        if header != list(COLUMNS):
            raise ValueError('Unexpected TwiML evidence format')
    rows = collect(log) if log else saved
    used = validate(rows, symbols)
    if update:
        for family, parent, child, _, _, attrs, _, tests in saved:
            key = family, parent, child
            if tests and (key not in used or set(attrs.split()) - used[key]):
                raise ValueError(f'Lost TwiML evidence for {key}')
        with EVIDENCE.open('w', encoding='utf-8', newline='') as stream:
            writer = csv.writer(stream, lineterminator='\n')
            writer.writerow(COLUMNS)
            writer.writerows(rows)
    elif rows != saved:
        raise ValueError('Review changes to the observed TwiML before updating evidence')
    for family in ('Voice', 'Messaging'):
        top = [(p, parent, child) for p, parent, child, *_ in rows if p == family and parent == 'Response']
        nested = [(p, parent, child) for p, parent, child, *_ in rows if p == family and parent not in ('', 'Response')]
        print(f'TwiML {family}: {sum(key in used for key in top)}/{len(top)} root commands, '
              f'{sum(key in used for key in nested)}/{len(nested)} nested edges.')
