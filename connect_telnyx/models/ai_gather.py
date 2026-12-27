"""Typed, bounded collection for one published TeXML AI Gather step."""
import base64
import json
import re

from lxml import etree
from markupsafe import Markup

from odoo import _ as translate
from odoo.exceptions import ValidationError


NAME = re.compile(r'[a-z][a-z0-9_]{0,39}')
BAD_TEXT = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]')
TYPES = ('string', 'integer', 'boolean')
MAX_RESULT = 16384


def _text(value, limit):
    return isinstance(value, str) and len(value) <= limit and not BAD_TEXT.search(value)


def check_gather(node):
    """Allow incomplete drafts without accepting arbitrary JSON Schema."""
    answers = node.get('answers', [])
    if (not _text(node.get('prompt', ''), 1000)
            or not _text(node.get('match', ''), 40)
            or not _text(node.get('equals', ''), 120)
            or type(node.get('retain', False)) is not bool
            or not isinstance(answers, list) or len(answers) > 8):
        raise ValidationError('Use a short greeting and up to eight AI Gather fields.')
    for item in answers:
        if (not isinstance(item, dict) or set(item) != {'name', 'type', 'description'}
                or not _text(item['name'], 40) or not _text(item['description'], 300)
                or item['type'] not in TYPES):
            raise ValidationError('Use a name, type and short description for each AI Gather field.')


def gather_issues(node):
    answers = node.get('answers', [])
    if not node.get('prompt', '').strip() or not answers:
        yield 'Enter a greeting and at least one required field.'
    names = {a['name'] for a in answers}
    if len(names) != len(answers) or any(not NAME.fullmatch(name) for name in names):
        yield 'Use unique field names starting with a lowercase letter, followed by lowercase letters, digits or _.'
    if any(not a['description'].strip() for a in answers):
        yield 'Explain what the assistant should collect for each field.'
    if node.get('match'):
        if (node['match'] not in {a['name'] for a in answers if a['type'] == 'string'}
                or not node.get('equals', '').strip()):
            yield 'Select a text field and enter a value to match.'
    elif node.get('equals'):
        yield 'Select a text field for the comparison.'


def gather_texml(node, url):
    """Telnyx requires CDATA for Parameters. Keep interpolation out of XML."""
    properties = {a['name']: {'type': a['type'], 'description': a['description']} for a in node['answers']}
    schema = {'type': 'object', 'properties': properties, 'required': list(properties)}
    root = etree.Element('Response')
    gather = etree.SubElement(root, 'AIGather', action=url, method='POST')
    etree.SubElement(gather, 'Greeting').text = node['prompt']
    etree.SubElement(gather, 'Parameters').text = etree.CDATA(json.dumps(schema).replace(']]>', r']]\u003e'))
    return etree.tostring(root, encoding='unicode')


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError('Duplicate field')
    return result


def gather_values(node, text, *, encoded=False):
    """Check both provider and preview data, including bool vs int in Python."""
    if not isinstance(text, str) or not 1 <= len(text) <= MAX_RESULT:
        return {}
    try:
        if encoded:
            text = base64.b64decode(text, validate=True).decode('utf-8')
        data = json.loads(text, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        return {}
    if encoded:
        if not isinstance(data, dict) or data.get('status') != 'valid':
            return {}
        data = data.get('result')
    if not isinstance(data, dict) or set(data) != {a['name'] for a in node['answers']}:
        return {}
    for answer in node['answers']:
        name, kind = answer['name'], answer['type']
        value = data[name]
        if kind == 'string':
            if not _text(value, 1000) or not value.strip():
                return {}
            data[name] = value.strip()
        elif kind == 'integer':
            if type(value) is not int or abs(value) > 9007199254740991:
                return {}
        elif type(value) is not bool:
            return {}
    return data


def gather_port(node, values):
    if not values:
        return 'incomplete'
    if node.get('match') and values[node['match']].casefold() == node['equals'].strip().casefold():
        return 'matched'
    return 'collected'


def answer_card(key, values, node, version, positions):
    """Render only retained answers. A removed version has no routing label."""
    header = [translate('Step %s', positions[key])] if key in positions else [key]
    names = list(values)
    if node:
        names = [a['name'] for a in node['answers'] if a['name'] in values]
        header.append(version.name)
        if not node.get('match') or isinstance(values.get(node['match']), str):
            port = gather_port(node, values)
            label = translate('Match') if port == 'matched' else translate('Collected')
            target = positions.get(node['exits'][port])
            if target:
                header.append('%s → %s' % (label, translate('Step %s', target)))
    items = []
    for name in names:
        value = values[name]
        if isinstance(value, bool):
            value = translate('Yes') if value else translate('No')
        items.append(Markup(
            '<div class="col-12 col-sm-6 text-break">'
            '<div class="small text-muted">%s</div>'
            '<div class="fw-semibold" dir="auto">%s</div></div>') % (
                name.replace('_', ' ').capitalize(), str(value)))
    return Markup(
        '<div class="border rounded p-3 mb-2">'
        '<div class="small text-muted text-break mb-2">%s</div>'
        '<div class="row g-2">%s</div></div>') % ('  ·  '.join(header), Markup('').join(items))
