"""Generate the reviewed request catalog. Never load a remote schema at runtime.

    curl -fsS https://api.elevenlabs.io/openapi.json -o /tmp/elevenlabs.json
    python3 tools/elevenlabs_contract.py /tmp/elevenlabs.json [--check] [--validate]

One entry per line keeps operation changes reviewable. The frozen subset
contains parameter names, wire types, required keys, limits, and alternatives.
The server retains responsibility for validating nested resource semantics.
"""
import argparse
import csv
import hashlib
import io
import json
import runpy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / 'connect_elevenlabs/api/operations.json'
COVERAGE = ROOT / 'specs/elevenlabs_api.csv'
PHASES = ('account', 'history', 'tools', 'quality', 'channels', 'speech')
ERP_SCOPE = ROOT / 'specs/elevenlabs_erp_scope.csv'
ERP_AREAS = ('reception', 'support', 'hold', 'training', 'dubbing', 'governance', 'reseller')
PATTERN_VALUES = {
    '^[1-9][0-9]*$': '1',
    '^[0-9*#wW]*$': '1',
    '^#[0-9A-Fa-f]{6}$': '#163956',
    '^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$': '#163956',
    r'^\d{4}-\d{2}-\d{2}$|^\d{4}$': '2026-01-15',
}
LABELS = {
    'generate': 'Create instrumental hold music',
    'smb_list_assets': 'List bookable assets',
    'smb_list_products': 'List products and stock',
    'smb_list_customer_facing_agents': 'List receptionists',
    'smb_list_agent_procedures': 'List receptionist procedures',
    'smb_list_workspace_phone_assignments': 'List Reception phone assignments',
    'smb_get_agent_info': 'Get business profile and currency',
    'smb_assign_phone_number': 'Assign or acquire a phone number',
    'smb_update_product_stock': 'Set stock after checking quantity',
    'smb_adjust_product_stock': 'Adjust stock at a location',
    'get_ticket': 'Open a support ticket',
    'create_ticket_message': 'Reply to a support ticket',
    'post_agent_hold_audio_route': 'Replace agent hold audio',
    'add_from_file': 'Add a pronunciation dictionary from a file',
    'add_from_rules': 'Add a pronunciation dictionary from rules',
    'get_knowledge_base_dependent_agents': 'List agents using a document',
    'get_tool_dependent_agents_route': 'List agents using a tool',
}
ACRONYMS = {name.title(): name for name in (
    'API', 'ID', 'IDs', 'LLM', 'LLMs', 'MCP', 'PLS', 'PVC', 'RAG', 'SIP', 'URL', 'WhatsApp', 'v2',
)}

OBSERVATIONS = ROOT / 'specs/elevenlabs_live_2026_12_22.csv'
LIFECYCLES = ROOT / 'specs/elevenlabs_write_2026_12_22.csv'
FOLLOWUP = ROOT / 'specs/elevenlabs_followup_2026_12_22.csv'


def observations():
    """Never infer live results from transport tests or a later contract."""
    by_name = {}
    with OBSERVATIONS.open(encoding='utf-8', newline='') as stream:
        for row in csv.DictReader(stream):
            name = row['operation_id']
            if name in by_name:
                raise ValueError(f'Duplicate live observation for {name}.')
            if (row['method'] not in ('GET', 'POST')
                    or row['preflight'] not in ('Not run', 'HTTP 200')
                    or row['method'] != 'GET' and row['preflight'] != 'Not run'):
                raise ValueError(f'Unexpected method for the read-only verification of {name}.')
            if (row['client_http'], row['response_schema']) not in {
                    ('200', 'Match'), ('200', 'Difference'), ('404', 'Error response')}:
                raise ValueError(f'Unexpected live result for {name}.')
            by_name[name] = row
    # Lifecycle checks also read back the objects they create. Keep each route
    # once, and never replace the original preflight evidence on overlapping reads.
    seen = set()
    with LIFECYCLES.open(encoding='utf-8', newline='') as stream:
        for row in csv.DictReader(stream):
            name = row['operation_id']
            if name in seen:
                raise ValueError(f'Duplicate lifecycle observation for {name}.')
            seen.add(name)
            # The only non-mutating POSTs in this run were also in the read-only run.
            read = row['method'] == 'GET' or name in by_name
            if (row['method'] not in ('GET', 'POST', 'PUT', 'PATCH', 'DELETE')
                    or row['effect'] != ('Read' if read else 'Write')):
                raise ValueError(f'Unexpected lifecycle method or effect for {name}.')
            if (int(row['successful_requests']) < 1 or min(int(row['http_400']), int(row['timeout'])) < 0
                    or row['odoo_shell'] not in ('Yes', 'No')):
                raise ValueError(f'Invalid lifecycle evidence for {name}.')
            if (row['client_http'], row['response_schema']) not in {
                    ('200', 'Match'), ('201', 'Match'), ('200', 'Difference'), ('200', 'Open schema'),
                    ('200', 'Bytes'), ('200', 'No content'), ('204', 'No content'), ('204', 'Status difference')}:
                raise ValueError(f'Unexpected lifecycle result for {name}.')
            if name in by_name and any(by_name[name][key] != row[key] for key in (
                    'method', 'path', 'client_http', 'response_schema', 'openapi_sha256_prefix')):
                raise ValueError(f'Reconcile conflicting observations for {name}.')
            by_name.setdefault(name, row)
    # Keep the original runs intact. Rechecks attest to a new schema but
    # cannot replace an unrelated route or turn a denial into a success.
    seen.clear()
    with FOLLOWUP.open(encoding='utf-8', newline='') as stream:
        for row in csv.DictReader(stream):
            name = row['operation_id']
            previous = by_name.get(name)
            if (name in seen or int(row['requests']) < 1
                    or not previous and row['method'] != 'GET'
                    or previous and any(previous[k] != row[k] for k in ('method', 'path'))):
                raise ValueError(f'Unexpected follow-up operation for {name}.')
            seen.add(name)
            if row['effect'] != (previous or {}).get('effect', 'Read'):
                raise ValueError(f'Unexpected follow-up effect for {name}.')
            if (row['client_http'], row['response_schema']) not in {
                    ('200', 'Match'), ('200', 'Open schema'), ('200', 'Difference'),
                    ('402', 'Error response'), ('403', 'Error response')}:
                raise ValueError(f'Unexpected follow-up result for {name}.')
            by_name[name] = row
    return by_name


def schema_fingerprint(schema, operation):
    """Include nested inputs and responses even when the form's top-level fields stay unchanged."""
    refs = {}

    def visit(value):
        if isinstance(value, dict):
            name = value.get('$ref')
            if isinstance(name, str) and name.startswith('#/') and name not in refs:
                target = schema
                for part in name[2:].split('/'):
                    target = target[part.replace('~1', '/').replace('~0', '~')]
                refs[name] = target
                visit(target)
            for item in value.values():
                visit(item)
        if isinstance(value, list):
            for item in value:
                visit(item)

    visit(operation)
    raw = json.dumps([operation, refs], sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(raw.encode()).hexdigest()[:20]


def coverage(schema, operations, observed):
    rules = runpy.run_path(str(OUTPUT.with_name('policy.py')))
    out = io.StringIO()
    writer = csv.writer(out, lineterminator='\n')
    writer.writerow(['phase', 'area', 'operation_id', 'method', 'path', 'python', 'access',
                     'interface', 'controls_or_workflow', 'mock_http_test', 'preflight_2026_12_22',
                     'client_http_2026_12_22', 'response_schema_2026_12_22', 'openapi_sha256_prefix'])
    if not observed.keys() <= operations.keys():
        raise ValueError('Review the dated observations before removing an operation.')
    order = PHASES + ERP_AREAS
    for name in sorted(operations, key=lambda op: (order.index(operations[op]['area']), op)):
        spec = operations[name]
        options = rules['policy'](name)
        if not options:
            raise ValueError(f'Classify {name} in api/policy.py first.')
        raw = schema['paths'][spec['path']][spec['method'].lower()]
        fingerprint = schema_fingerprint(schema, raw)
        observation = observed.get(name, {})
        if observation and (spec['method'] != observation['method'] or spec['path'] != observation['path']
                            or fingerprint != observation['openapi_sha256_prefix']):
            # Never carry a dated check forward to a different contract.
            observation = {'response_schema': 'Contract changed'}
        mode = options['mode']
        access = 'Connect Admin'
        if mode == 'catalog':
            controls = ['Confirm preview' if options['review'] else 'Read']
            if options['managed']:
                controls.append('Managed ' + options['managed'])
            if options['voice']:
                controls.append('Sample rights')
            if options['memory']:
                controls.append('Identity and authority')
            if options['mcp']:
                controls.append('Workspace MCP')
            if options['system']:
                access = 'Connect Admin + Settings'
            if options['contact']:
                controls.append('Recipients')
            if options['media_rights']:
                controls.append('Media rights')
            if options['impact']:
                controls.append('Access or cost')
            if spec['area'] == 'reception':
                controls.append('Company workspace')
            if spec['area'] == 'reseller':
                controls.append('Reseller enabled')
            notes = ' / '.join(controls)
        elif mode == 'form':
            notes = options['action']
        else:
            notes = options['reason']
            access = 'Private Python only'
            if name == 'register_twilio_call':
                access = 'Verified Twilio webhook'
        phase = 7 if spec['area'] in ERP_AREAS else PHASES.index(spec['area']) + 1
        writer.writerow([phase, spec['area'], name, spec['method'], spec['path'],
                         'Client.request / Client.stream', access, mode, notes,
                         'test_contract.TestContract.test_all_reviewed_operations',
                         observation.get('preflight', 'Not run'),
                         observation.get('client_http', 'Not run'),
                         observation.get('response_schema', 'Not run'), fingerprint])
    return out.getvalue()


def area(path, method):
    parts = path.split('/')
    product = parts[2]
    if product != 'convai':
        if path.startswith('/v1/workspace/webhooks'):
            return 'history'
        if (product in ('models', 'user', 'usage') or path.startswith('/v1/workspace/analytics')
                or path in ('/v1/voices', '/v2/voices')):
            return 'account'
        if product in (
            'voices', 'shared-voices', 'similar-voices', 'text-to-speech', 'text-to-voice',
            'speech-to-text', 'pronunciation-dictionaries', 'audio-isolation', 'audio-effects',
            'forced-alignment', 'history', 'text-to-dialogue', 'voice-changer',
            'single-use-token', 'speech-engine',
        ):
            return 'speech'
        return None
    route = parts[4:] if parts[3] == 'scoped' else parts[3:]
    root = route[0]
    if root in ('tools', 'mcp-servers', 'users') or set(route) & {
        'knowledge-base', 'procedures', 'user-memory', 'subagent-dependents',
    }:
        return 'tools'
    if set(route) & {
        'agent-testing', 'test-invocations', 'issues', 'analysis-items', 'analytics',
        'run-tests', 'drafts', 'branches', 'deployments', 'versions', 'merge-proposals',
        'topics', 'analysis', 'llm-usage', 'dashboard',
    }:
        return 'quality'
    if root in ('conversations', 'tags'):
        if 'turns' in route or (root == 'conversations' and method == 'POST' and (len(route) == 1 or
                                                     set(route) & {'messages', 'files', 'stop'})):
            return 'channels'
        return 'history'
    if root in (
        'phone-numbers', 'v2', 'conversation', 'realtime', 'batch-calling', 'twilio',
        'sip-trunk', 'whatsapp', 'whatsapp-accounts', 'exotel', 'outbound-campaigns',
    ) or set(route) & {'widget', 'link', 'hold-audio', 'avatar'}:
        return 'channels'
    if root in ('settings', 'secrets', 'environments', 'environment-variables', 'agents', 'llm'):
        return 'account'
    raise ValueError(f'Classify {method} {path} before regenerating the contract')


def erp_scope():
    """Keep the inclusion and exclusion decisions reviewable by method and path."""
    rows = {}
    with ERP_SCOPE.open(encoding='utf-8', newline='') as stream:
        for row in csv.DictReader(stream):
            name = row['operation_id']
            if name in rows or not row['reason'] or row['area'] not in (*ERP_AREAS, 'excluded'):
                raise ValueError(f'Invalid ERP scope for {name}.')
            rows[name] = row
    return rows


def generate(schema):
    models = schema['components']['schemas']
    scope = erp_scope()

    def resolve(spec):
        if '$ref' not in spec:
            return spec
        # OpenAPI 3.1 applies sibling constraints (e.g. minimum name length)
        # in addition to the referenced definition.
        return {**models[spec['$ref'].split('/')[-1]], **spec}

    def variants(spec):
        spec = resolve(spec)
        choices = spec.get('oneOf') or spec.get('anyOf')
        return [part for item in choices for part in variants(item)] if choices else [spec]

    def example(spec, depth=0):
        # Expand required children and discriminator constants. Avoid copying
        # provider examples, which can include IDs, URLs or long prompts.
        choices = [item for item in variants(spec) if item.get('type') != 'null']
        props = choices[0] if choices else {}
        if 'const' in props:
            return props['const']
        if 'enum' in props:
            return props['enum'][0]
        if props.get('pattern') in PATTERN_VALUES:
            return PATTERN_VALUES[props['pattern']]
        if props.get('default') is not None and not isinstance(props['default'], (dict, list)):
            return props['default']
        if props.get('type') == 'array':
            if depth >= 9:
                return []
            return [example(props.get('items', {}), depth + 1)] * max(1, props.get('minItems', 1))
        if props.get('type') == 'object':
            if depth >= 9:
                return {}
            fields = props.get('properties', {})
            if not fields and props.get('minProperties') and isinstance(props.get('additionalProperties'), dict):
                return {'segment_id': example(props['additionalProperties'], depth + 1)}
            required = props.get('required', [])
            keys = [k for k, item in fields.items() if k in required or 'const' in item]
            if not keys and depth < 2:
                keys = [k for k, v in fields.items() if v.get('default') is not None][:3]
                if not keys:
                    keys = list(fields)[:2]
            return {k: example(fields[k], depth + 1) for k in keys}
        if props.get('type') in ('number', 'integer'):
            return max(props.get('minimum', 0), int(props.get('exclusiveMinimum', -1)) + 1)
        if props.get('type') == 'boolean':
            return False
        return 'x' * max(1, props.get('minLength', 1))

    def field(spec):
        choices = variants(spec)
        kinds = []
        for candidate in choices:
            kind = candidate.get('type', 'any')
            if candidate.get('format') == 'binary':
                kind = 'file'
            if kind == 'array' and candidate['items'].get('format') == 'binary':
                kind = 'files'
            if kind not in kinds:
                kinds.append(kind)
        details = {'type': '|'.join(kinds)}
        non_null = [c for c in choices if c.get('type') != 'null']
        if len(non_null) == 1:
            props = non_null[0]
            for key in ('minimum', 'maximum', 'exclusiveMinimum', 'exclusiveMaximum', 'minItems', 'maxItems',
                        'minLength', 'maxLength', 'minProperties', 'maxProperties', 'pattern', 'const'):
                if key in props:
                    details[key] = props[key]
        if spec.get('enum'):
            details['enum'] = spec['enum']
        elif len(non_null) > 1 and all(c.get('enum') or 'const' in c for c in non_null):
            details['enum'] = list(dict.fromkeys(item for c in non_null for item in (c.get('enum') or [c['const']])))
        elif len(non_null) == 1 and non_null[0].get('enum'):
            details['enum'] = non_null[0]['enum']
        if 'array' in kinds or 'object' in kinds:
            details['example'] = example(spec)
        return details

    operations = {}
    for path, methods in schema['paths'].items():
        if not path.startswith(('/v1/', '/v2/')):
            continue
        for verb, spec in methods.items():
            method = verb.upper()
            if spec.get('deprecated'):
                continue
            operation = spec['operationId']
            section = area(path, method)
            if not section:
                row = scope.pop(operation, None)
                if not row or (method, path) != (row['method'], row['path']):
                    raise ValueError(f'Review the ERP scope for {method} {path}.')
                section = row['area']
                if section == 'excluded':
                    continue
            if operation in operations:
                raise ValueError(f'Duplicate operation {operation}')
            title = ' '.join(ACRONYMS.get(word, word) for word in spec.get('summary', operation).split())
            entry = {'area': section, 'method': method, 'path': path, 'title': LABELS.get(operation, title)}
            success = next((r for status, r in spec['responses'].items() if status.startswith('2')), {})
            mime = next(iter(success.get('content', {})), None)
            if mime and mime != 'application/json':
                entry['response'] = mime
            if operation in ('text_to_speech_stream_with_timestamps', 'text_to_dialogue_stream_with_timestamps'):
                entry['response'] = 'application/x-ndjson'
            if operation == 'stream_project_snapshot_audio_endpoint':
                entry['response'] = 'audio/mpeg'
            for param in spec.get('parameters', []):
                if param['name'] == 'xi-api-key':
                    continue
                params = entry.setdefault(param['in'] + '_params', {})
                params[param['name']] = field(param['schema'])
                if param.get('required'):
                    params[param['name']]['required'] = True
            request = spec.get('requestBody')
            if request:
                ((mime, content),) = request['content'].items()
                assert mime in ('application/json', 'multipart/form-data')
                if mime == 'multipart/form-data':
                    entry['multipart'] = True
                entry['body'] = []
                for shape in variants(content['schema']):
                    if shape.get('type') == 'null':
                        continue
                    assert shape.get('type') == 'object', operation
                    form = {k: field(v) for k, v in shape.get('properties', {}).items()}
                    for name in shape.get('required', []):
                        form[name]['required'] = True
                    entry['body'].append(form)
                if request.get('required'):
                    entry['required'] = True
            if operation == 'generate':
                # Connect only consumes instrumental queue audio, never lyrics,
                # song plans, references, stems or custom music models.
                form, = entry['body']
                entry['body'] = [{
                    'prompt': dict(form['prompt'], type='string', minLength=1, required=True),
                    # The receiving agent's hold-audio upload accepts at most three minutes.
                    'music_length_ms': dict(form['music_length_ms'], type='integer', maximum=180000, required=True),
                    'model_id': {'type': 'string', 'const': 'music_v2', 'required': True},
                    'force_instrumental': {'type': 'boolean', 'const': True, 'required': True},
                }]
                entry['query_params']['output_format'] = {
                    'type': 'string', 'const': 'mp3_48000_128', 'required': True,
                }
                entry['required'] = True
                entry['response'] = 'audio/mpeg'
            operations[operation] = entry
    if scope:
        raise ValueError(f'Review removed or reclassified operations: {sorted(scope)}')
    return operations


def validate(schema, operations):
    """Validate form skeletons locally against the original request schemas, including nested references."""
    try:
        from jsonschema import Draft202012Validator
    except ImportError:
        raise SystemExit('Install jsonschema in a development environment for --validate.') from None

    def value(field):
        if field.get('enum'):
            return field['enum'][0]
        if 'const' in field:
            return field['const']
        if 'example' in field:
            return field['example']
        if field.get('pattern') in PATTERN_VALUES:
            return PATTERN_VALUES[field['pattern']]
        return {
            'integer': max(int(field.get('minimum', 1)), int(field.get('exclusiveMinimum', 0)) + 1),
            'number': field.get('minimum', 1), 'string': 'x' * max(1, field.get('minLength', 1)),
            'boolean': True, 'file': 'file.bin', 'files': ['file.bin'],
        }[field['type'].split('|')[0]]

    def check(spec, example, location):
        validator = Draft202012Validator({'components': schema['components'], **spec})
        if error := next(validator.iter_errors(example), None):
            raise ValueError(f'Invalid example for {location} {error.json_path}: {error.message}')

    parameters = variants = 0
    for name, operation in operations.items():
        raw = schema['paths'][operation['path']][operation['method'].lower()]
        for field in raw.get('parameters', []):
            if field['name'] == 'xi-api-key':
                continue
            details = operation[field['in'] + '_params'][field['name']]
            check(field['schema'], value(details), name + ' ' + field['name'])
            parameters += 1
        for index, form in enumerate(operation.get('body', [])):
            spec = next(iter(raw['requestBody']['content'].values()))['schema']
            example = {key: value(v) for key, v in form.items()}
            minimal = {key: example[key] for key, v in form.items() if v.get('required') or 'const' in v}
            location = f'{name} variant {index + 1}'
            check(spec, minimal, location)
            check(spec, example, location)
            variants += 1
    print(f'Validated {parameters} parameters and {variants} minimal and full body variants')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('schema', type=Path)
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--validate', action='store_true', help='Check all form examples using jsonschema.')
    args = parser.parse_args()
    source = json.loads(args.schema.read_text())
    ops = generate(source)
    if args.validate:
        validate(source, ops)
    lines = [json.dumps(name) + ': ' + json.dumps(ops[name], separators=(',', ':')) for name in sorted(ops)]
    rendered = '{\n' + ',\n'.join(lines) + '\n}\n'
    observed = observations()
    matrix = coverage(source, ops, observed)
    for path, data in [(OUTPUT, rendered), (COVERAGE, matrix)]:
        if args.check:
            if not path.exists() or path.read_text(encoding='utf-8') != data:
                raise SystemExit(f'ElevenLabs contract or policy changed. Review {path.name}.')
        else:
            path.write_text(data, encoding='utf-8')
    writes = sum(row.get('effect') == 'Write' for row in observed.values())
    print(f'{len(ops)} active operations, {len(observed)} distinct dated observations including {writes} writes')
