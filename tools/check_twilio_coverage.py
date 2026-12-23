#!/usr/bin/env python3
"""Check or refresh the Twilio audit. Uses only Python's standard library.

See specs/plans/2026-12-22-twilio-progress.md for the baseline, commands and scope.
"""

import argparse
import ast
from collections import defaultdict
import csv
from dataclasses import dataclass, field
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import sys

import twilio_webhooks
import twilio_twiml

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / 'specs/plans/2026-12-22-twilio-api.csv'
EVIDENCE = BASELINE.with_name('2026-12-22-twilio-evidence.csv')
BASELINE_HASH = '13151c077a5b57304beb66bc0e34401ab3acd4652ab41a5c9d638dd577a3291c'
# Sorted filenames and SHA-256 digests of the 30 referenced Twilio JSON files.
SCHEMA_HASH = '790cef796516f44e39bf3c98fc0f15589df779e93923bd32b487a46f39431507'
RESOURCES = BASELINE.with_name('2026-12-22-twilio-resources.csv')
FIELDS = BASELINE.with_name('2026-12-22-twilio-fields.csv')
SDK = '9.14.1'
COLUMNS = ['spec', 'operation_id', 'sources', 'tests', 'body_fields', 'query_fields', 'http_statuses', 'sdk']


@dataclass
class Proof:
    sources: set = field(default_factory=set)
    tests: set = field(default_factory=set)
    fields: set = field(default_factory=set)
    query: set = field(default_factory=set)
    statuses: set = field(default_factory=set)


def baseline():
    if hashlib.sha256(BASELINE.read_bytes()).hexdigest() != BASELINE_HASH:
        raise ValueError('The historical baseline changed. Keep the original file and version a new audit.')
    with BASELINE.open(encoding='utf-8-sig', newline='') as stream:
        header, *rows = csv.reader(stream)
    index = {tuple(row[3:5]): row for row in rows}
    if len(index) != len(rows) or len({tuple(row[5:8]) for row in rows}) != len(rows):
        raise ValueError('Ambiguous endpoint or operation in baseline')
    return header, index


def resources(index):
    notes = {}
    with RESOURCES.open(encoding='utf-8', newline='') as stream:
        for record in csv.DictReader(stream):
            if (not record['reference'] or record['match'] not in ('Обзор', 'HTTP')
                    or not record['account'] or not record['region']
                    or record['release'] != 'Уточнить' and not record['release_source']):
                raise ValueError(f'Incomplete resource: {record["reference"]}')
            for operation in record['operations'].split():
                key = record['spec'], operation
                if key in notes:
                    raise ValueError(f'Duplicate reference for {key}')
                notes[key] = record
    if notes.keys() != {key for key, row in index.items() if row[0] == 'Основные'}:
        raise ValueError('The references must cover exactly the core Voice and Messaging operations')
    return notes


def evidence():
    proofs = {}
    with EVIDENCE.open(encoding='utf-8', newline='') as stream:
        rows = csv.reader(stream)
        if next(rows, []) != COLUMNS:
            raise ValueError('Unexpected evidence columns')
        for spec, operation, sources, tests, fields, query, statuses, sdk in rows:
            if sdk != SDK:
                raise ValueError(f'Expected Twilio SDK {SDK}')
            key = spec, operation
            if key in proofs:
                raise ValueError(f'Duplicate proof for {key}')
            proofs[key] = Proof(set(sources.split()), set(tests.split()), set(fields.split()),
                                set(query.split()), set(statuses.split()))
    return proofs


def successful(key, code):
    # These GETs return JSON redirect_to with HTTP 307 as their only
    # success response. The SDK parses it with redirects disabled.
    redirect = {('messaging_v1', 'FetchDeactivation'), ('bulkexports_v1', 'FetchDay'),
                ('api_v2010', 'FetchRecordingAddOnResultPayloadData')}
    return str(code).startswith('2') or (key in redirect and str(code) == '307')


def trace(log):
    proofs = defaultdict(Proof)
    results, versions = [], []
    with log.open(encoding='utf-8') as stream:
        for line in stream:
            if 'odoo.tests.result:' in line:
                results.append(line)
            if line.startswith('TWILIO_AMBIGUOUS'):
                raise ValueError('Ambiguous SDK path')
            if line.startswith('TWILIO_SDK '):
                versions.append(line.split()[1])
            if line.startswith('TWILIO_TEST '):
                spec, operation, source, test, fields, query, status = json.loads(line.split(' ', 1)[1])
                proof = proofs[spec, operation]
                proof.statuses.add(str(status))
                if not successful((spec, operation), status):
                    continue
                proof.sources.add(source)
                proof.tests.add(test)
                proof.fields.update(fields)
                proof.query.update(query)
    if versions != [SDK]:
        raise ValueError(f'Expected a single run with Twilio SDK {SDK}')
    if len(results) != 1 or not re.search(r'tests\.result: 0 failed, 0 error\(s\) of [1-9]\d* tests', results[0]):
        raise ValueError('A single successful Odoo test run is required')
    return {key: proof for key, proof in proofs.items() if proof.sources}


@lru_cache(maxsize=None)
def symbols(relative):
    tree = ast.parse((ROOT / 'connect_twilio' / relative).read_text(encoding='utf-8'))
    classes = [(node.name + '.', node) for node in tree.body if isinstance(node, ast.ClassDef)]
    return {prefix + node.name: node.lineno for prefix, parent in [('', tree), *classes]
            for node in parent.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}


def check(index, proofs):
    missing = {key for key, row in index.items() if row[8] == 'Есть вызов'} - proofs.keys()
    if missing:
        raise ValueError(f'Missing evidence for previous calls: {sorted(missing)}')
    for key, proof in proofs.items():
        if key not in index or not proof.sources or not proof.tests:
            raise ValueError(f'Incomplete or unknown operation: {key}')
        for references, prefix in ((proof.sources, r'(models|controllers|wizard)/'),
                                   (proof.tests, r'tests/test_')):
            for reference in references:
                path, symbol = reference.split(':')
                if (not re.fullmatch(prefix + r'\w+\.py', path) or symbol not in symbols(path)
                        or references is proof.tests and not symbol.split('.')[-1].startswith('test_')):
                    raise ValueError(f'{key}: missing symbol {reference}')
        if (not any(successful(key, code) for code in proof.statuses)
                or not all(re.fullmatch('[2-5][0-9]{2}', code) for code in proof.statuses)):
            raise ValueError(f'{key}: expected a successful SDK response')
        if not all(re.fullmatch(r'[A-Za-z][A-Za-z0-9._-]{0,80}[<>]?', name) for name in proof.fields | proof.query):
            raise ValueError(f'{key}: invalid field identifier')


def properties(root, schema):
    if '$ref' in schema:
        ref = root
        for key in schema['$ref'].removeprefix('#/').split('/'):
            ref = ref[key]
        return properties(root, ref)
    fields = set(schema.get('properties', {}))
    for combination in ('oneOf', 'allOf', 'anyOf'):
        for part in schema.get(combination, []):
            fields.update(properties(root, part))
    return fields


@dataclass
class Contract:
    body: set
    query: set
    response: set
    statuses: set


def schemas(directory, index, proofs):
    roots = {}
    digest = hashlib.sha256()
    for spec in sorted({spec for spec, _ in index} - {'comms_v1'}):
        path = directory / f'twilio_{spec}.json'
        data = path.read_bytes()
        digest.update(path.name.encode() + b'\0' + hashlib.sha256(data).digest())
        roots[spec] = json.loads(data)
    if digest.hexdigest() != SCHEMA_HASH:
        raise ValueError('Expected the original Twilio JSON files at a3e114330c3a24cf88118553ce9d4c69b7c0b67c')
    declared = {}
    for key, row in index.items():
        spec, operation = key
        if spec == 'comms_v1':
            continue  # The separate Bulk Messaging appendix comes from the API reference.
        method, host, path = row[5:8]
        root = roots[spec]
        resource = root['paths'][path]
        op = resource[method.lower()]
        servers = op.get('servers', resource.get('servers', root.get('servers', [])))
        if operation != op['operationId'] or not any(s['url'] == 'https://' + host for s in servers):
            raise ValueError(f'Endpoint mismatch for {key}')
        content = op.get('requestBody', {}).get('content', {})
        body = set().union(*(properties(root, item['schema']) for item in content.values()))
        query = {item['name'] for item in resource.get('parameters', []) + op.get('parameters', [])
                 if item.get('in') == 'query'}
        response = set()
        for code, result in op['responses'].items():
            if successful(key, code):
                for item in result.get('content', {}).values():
                    response.update(properties(root, item.get('schema', {})))
        statuses = set(op['responses'])
        declared[key] = Contract(body, query, response, statuses)
        proof = proofs.get(key, Proof())
        unexpected = ((proof.fields - body) | (proof.query - query)
                      | ({code for code in proof.statuses if successful(key, code)} - statuses))
        if unexpected:
            raise ValueError(f'{key}: fields or success codes absent from OpenAPI: {sorted(unexpected)}')
    print(f'OpenAPI: {len(roots)} files, {len(declared)} verified operations.')
    return declared


def field_notes(index, proofs, declared):
    """Explain the remaining names without inflating the successful request count."""
    core = {key for key, row in index.items() if row[0] == 'Основные' and key in proofs}
    notes = defaultdict(list)
    annotated = set()
    with FIELDS.open(encoding='utf-8', newline='') as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != ['spec', 'operations', 'location', 'fields', 'reason', 'note']:
            raise ValueError('Unexpected field review format')
        for record in reader:
            if None in record or None in record.values():
                raise ValueError(f'Invalid number of columns in field review at line {reader.line_num}')
            part = record['location']
            body = part == 'body'
            reason, note = record['reason'], record['note']
            names, operations = record['fields'].split(), record['operations'].split()
            if (part not in ('body', 'query') or not reason.strip() or not note.strip()
                    or not names or not operations or any(c in reason + note for c in '\r\n')):
                raise ValueError(f'Incomplete field review: {record}')
            for operation in operations:
                key = record['spec'], operation
                if key not in core:
                    raise ValueError(f'Field review outside verified core: {key}')
                used = proofs[key].fields if body else proofs[key].query
                for name in names:
                    tag = key, part, name
                    if tag in annotated or name in used or not re.fullmatch(r'[A-Za-z][A-Za-z0-9._-]*[<>]?', name):
                        raise ValueError(f'Duplicate, invalid or already verified field: {tag}')
                    annotated.add(tag)
                notes[key].append(f'{reason} · {" ".join(names)} — {note}')
    if declared:
        expected = {(key, part, name) for key in core
                    for part, missing in (('body', declared[key].body - proofs[key].fields),
                                          ('query', declared[key].query - proofs[key].query))
                    for name in missing}
        if annotated != expected:
            raise ValueError(f'Review the remaining request fields: {sorted(annotated ^ expected)}')
    print(f'Field review: {len(annotated)} remaining body and query names in {len(notes)} operations.')
    return {key: '\n'.join(lines) for key, lines in notes.items()}


def save(proofs):
    with EVIDENCE.open('w', encoding='utf-8', newline='') as stream:
        writer = csv.writer(stream, lineterminator='\n')
        writer.writerow(COLUMNS)
        for key, proof in sorted(proofs.items()):
            parts = (proof.sources, proof.tests, proof.fields, proof.query, proof.statuses)
            writer.writerow([*key, *(' '.join(sorted(values)) for values in parts), SDK])


def export(path, header, index, proofs, declared, notes, details):
    protected = (BASELINE, EVIDENCE, RESOURCES, FIELDS, twilio_webhooks.EVIDENCE, twilio_twiml.EVIDENCE)
    if path.exists() and any(path.samefile(source) for source in protected):
        raise ValueError('Choose an export path outside the baseline and evidence files')
    header[8] = 'В коде a0b5c0e9'
    header[11] = 'Комментарий исходного аудита'
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream, lineterminator='\n')
        writer.writerow([*header[:8], header[8], 'Тест SDK', 'Проверено полей тела', 'Всего полей тела',
                         'Переданные поля', 'Остальные поля', 'Методы connect_twilio', 'Тесты Odoo',
                         'SDK', 'HTTP в тестах', 'HTTP в схеме', 'Параметры запроса', 'Остальные параметры',
                         'Поля успешного ответа', 'Статус продукта', 'Источник статуса', 'Регион', 'Условия',
                         'Сверка справочника', 'Справочник Twilio', *header[9:], 'Почему остались параметры'])
        for key, row in index.items():
            proof = proofs.get(key, Proof())
            tested = key in proofs
            contract = declared.get(key, Contract(set(), set(), set(), set()))
            body = contract.body
            note = notes.get(key, {})
            release = note.get('release_source')
            url = 'https://www.twilio.com/docs/' + note['reference'] if note else ''
            if row[3] == 'comms_v1':
                url = row[12]
            status = 'Нет подтверждения'
            if tested:
                status = 'Есть ответ 307' if successful(key, 307) else 'Есть ответ 2xx'
            writer.writerow([*row[:9], status, len(proof.fields) if body and tested else '', len(body) or '',
                             ' '.join(sorted(proof.fields)), ' '.join(sorted(body - proof.fields)),
                             ' | '.join(sorted(proof.sources)), ' | '.join(sorted(proof.tests)), SDK if tested else '',
                             ' '.join(sorted(proof.statuses)), ' '.join(sorted(contract.statuses)),
                             ' '.join(sorted(proof.query)), ' '.join(sorted(contract.query - proof.query)),
                             ' '.join(sorted(contract.response)), note.get('release', row[11] if row[3] == 'comms_v1' else ''),
                             'https://www.twilio.com/' + release if release else '', note.get('region', ''),
                             note.get('account', ''), note.get('match', ''), url, *row[9:], details.get(key, '')])


def report(index, proofs, declared):
    for scope in ('Основные', 'Смежные', 'Дополнение'):
        keys = {key for key, row in index.items() if row[0] == scope}
        old = sum(index[key][8] == 'Есть вызов' for key in keys)
        print(f'{scope}: {old} -> {len(keys & proofs.keys())}/{len(keys)}')
        if scope == 'Основные':
            for stage in sorted({index[key][2] for key in keys}):
                subset = {key for key in keys if index[key][2] == stage}
                print(f'  {stage}: {len(subset & proofs.keys())}/{len(subset)}')
            bodies = [key for key in keys if key in proofs and declared.get(key) and declared[key].body]
            if bodies:
                used = sum(len(proofs[key].fields) for key in bodies)
                total = sum(len(declared[key].body) for key in bodies)
                print(f'Top-level body fields in {len(bodies)} core operations: {used}/{total}')
                observed = keys & proofs.keys()
                query = sum(len(proofs[key].query) for key in observed)
                available = sum(len(declared[key].query) for key in observed)
                print(f'Query parameters (including pagination): {query}/{available}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--openapi-dir', type=Path, help='Pinned twilio-oai/spec/json directory')
    parser.add_argument('--trace-log', type=Path, help='Combined output from trace_twilio_tests.py')
    parser.add_argument('--update', action='store_true', help='Refresh evidence after a verified run')
    parser.add_argument('--export', type=Path, help='Full before/after CSV (requires --openapi-dir)')
    args = parser.parse_args()
    if args.update and not (args.openapi_dir and args.trace_log):
        parser.error('--update requires --openapi-dir and --trace-log')
    if args.export and not args.openapi_dir:
        parser.error('--export requires --openapi-dir')
    header, index = baseline()
    notes = resources(index)
    proofs = trace(args.trace_log) if args.trace_log else evidence()
    check(index, proofs)
    declared = schemas(args.openapi_dir, index, proofs) if args.openapi_dir else {}
    if args.trace_log and EVIDENCE.exists():
        saved = evidence()
        lost = saved.keys() - proofs.keys()
        if lost:
            raise ValueError(f'Previously observed operations are missing: {sorted(lost)}')
        if not args.update:
            changed = sorted(key for key, proof in proofs.items() if proof != saved.get(key))
            if changed:
                raise ValueError(f'Trace differs from evidence, review before updating: {changed}')
    details = field_notes(index, proofs, declared)
    twilio_webhooks.verify(symbols, args.trace_log, args.update)
    twilio_twiml.verify(symbols, args.trace_log, args.update)
    if args.update:
        save(proofs)
    if args.export:
        export(args.export, header, index, proofs, declared, notes, details)
    report(index, proofs, declared)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError) as error:
        sys.exit(f'Audit failed: {error}')
