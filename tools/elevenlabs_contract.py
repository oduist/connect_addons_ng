"""Generate the reviewed request catalog. Never load a remote schema at runtime.

    curl -fsS https://api.elevenlabs.io/openapi.json -o /tmp/elevenlabs.json
    python3 tools/elevenlabs_contract.py /tmp/elevenlabs.json [--check]

One entry per line keeps operation changes reviewable. The frozen subset
contains parameter names, wire types, required keys, limits, and alternatives.
The server retains responsibility for validating nested resource semantics.
"""
import argparse
import json
from pathlib import Path

OUTPUT = Path(__file__).resolve().parents[1] / 'connect_elevenlabs/api/operations.json'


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


def generate(schema):
    models = schema['components']['schemas']

    def resolve(spec):
        return models[spec['$ref'].split('/')[-1]] if '$ref' in spec else spec

    def variants(spec):
        spec = resolve(spec)
        return [resolve(item) for item in spec.get('oneOf', spec.get('anyOf', [spec]))]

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
            for key in ('minimum', 'maximum', 'minItems', 'maxItems', 'minLength', 'maxLength', 'enum', 'const'):
                if key in props:
                    details[key] = props[key]
        return details

    operations = {}
    for path, methods in schema['paths'].items():
        if not path.startswith(('/v1/', '/v2/')):
            continue
        for verb, spec in methods.items():
            method = verb.upper()
            if spec.get('deprecated') or not (section := area(path, method)):
                continue
            operation = spec['operationId']
            if operation in operations:
                raise ValueError(f'Duplicate operation {operation}')
            entry = {'area': section, 'method': method, 'path': path}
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
            operations[operation] = entry
    return operations


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('schema', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    ops = generate(json.loads(args.schema.read_text()))
    lines = [json.dumps(name) + ': ' + json.dumps(ops[name], separators=(',', ':')) for name in sorted(ops)]
    rendered = '{\n' + ',\n'.join(lines) + '\n}\n'
    if args.check:
        if OUTPUT.read_text() != rendered:
            raise SystemExit('ElevenLabs API changed. Review the operation diff.')
    else:
        OUTPUT.write_text(rendered)
    print(f'{len(ops)} active operations')
