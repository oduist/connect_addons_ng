"""Pure validation of the versioned call flow document."""
import json
import re

from odoo.exceptions import ValidationError

from .ai_gather import check_gather, gather_issues

RESOURCES = {
    'schedule': 'connect.schedule', 'sound': 'connect.telnyx.sound',
    'menu': 'connect.telnyx.sound', 'employee': 'connect.user', 'contact': 'res.partner',
    'extension': 'connect.telnyx.exten', 'group': 'connect.telnyx.ring_group',
    'queue': 'connect.telnyx.queue', 'mailbox': 'connect.telnyx.mailbox',
    'texml': 'connect.telnyx.texml', 'ai': 'connect.telnyx.ai_assistant',
}
KINDS = set(RESOURCES) | {'start', 'form', 'number', 'hangup', 'ai_gather'}
DEFAULT_GRAPH = [
    {'id': 'start', 'type': 'start', 'exits': {'next': 'form'}},
    {'id': 'form', 'type': 'form', 'exits': {}},
]
DEFAULT_LAYOUT = {'start': [60, 110], 'form': [355, 110]}
LIMIT = 80
NODE_ID = re.compile(r'[A-Za-z][A-Za-z0-9_-]{0,39}')
E164 = re.compile(r'\+[1-9][0-9]{6,14}')
DIGITS = re.compile(r'[0-9*#]{1,6}')


def is_int(value, low=1, high=2147483647):
    return type(value) is int and low <= value <= high


def check_shape(graph, layout):
    """Drafts allow incomplete wiring, never malformed or unbounded values."""
    if (not isinstance(graph, list) or not 1 <= len(graph) <= LIMIT or not isinstance(layout, dict)
            or len(json.dumps([graph, layout], ensure_ascii=False)) > 100000):
        raise ValidationError('Use a graph with 1 to 80 nodes and a valid layout.')
    ids = set()
    for node in graph:
        if not isinstance(node, dict):
            raise ValidationError('Invalid node.')
        key, kind = node.get('id'), node.get('type')
        if not isinstance(key, str) or not NODE_ID.fullmatch(key) or key in ids:
            raise ValidationError('Each node needs its own identifier.')
        ids.add(key)
        if not isinstance(kind, str) or kind not in KINDS:
            raise ValidationError('Unsupported node type.')
        allowed = {'id', 'type', 'exits'}
        if kind in RESOURCES:
            allowed.add('ref')
            if node.get('ref') not in (False, None) and not is_int(node['ref']):
                raise ValidationError('Choose a resource by ID.')
        if kind == 'ai_gather':
            allowed.update({'answers', 'prompt', 'match', 'equals', 'retain'})
            check_gather(node)
        if kind == 'menu':
            allowed.update({'prompt', 'choices', 'input', 'timeout', 'attempts', 'digits'})
            choices = node.get('choices', [])
            if (not isinstance(choices, list) or len(choices) > 20
                    or any(not isinstance(c, dict) or set(c) - {'key', 'speech'}
                           or any(not isinstance(v, str) or len(v) > 100 for v in c.values())
                           for c in choices)):
                raise ValidationError('Use up to 20 menu choices with short spoken phrases.')
            if (not isinstance(node.get('prompt', ''), str) or len(node.get('prompt', '')) > 1200
                    or node.get('input', 'dtmf') not in ('dtmf', 'speech', 'dtmf speech')
                    or any(type(node.get(field, 0)) is not int for field in ('timeout', 'digits', 'attempts'))):
                raise ValidationError('Invalid menu settings.')
        if kind == 'schedule':
            allowed.update({'month_from', 'month_to', 'day_from', 'day_to'})
        if kind == 'sound':
            allowed.add('skip')
            if type(node.get('skip', False)) is not bool:
                raise ValidationError('Invalid skip option.')
        if kind == 'number':
            allowed.add('number')
            if not isinstance(node.get('number', ''), str) or len(node.get('number', '')) > 32:
                raise ValidationError('Invalid phone number.')
        exits = node.get('exits')
        if (set(node) - allowed or not isinstance(exits, dict) or len(exits) > 24 or any(
                not isinstance(k, str) or len(k) > 32 or not isinstance(v, str) or len(v) > 40
                for k, v in exits.items())):
            raise ValidationError('Unexpected node fields or invalid exits.')
    if any(key not in ids or not isinstance(xy, list) or len(xy) != 2 or
           not all(is_int(c, 0, 12000) for c in xy) for key, xy in layout.items()):
        raise ValidationError('The layout must contain valid node coordinates.')


def ports(node):
    kind = node['type']
    if kind in ('start', 'sound'):
        return ['next']
    if kind == 'schedule':
        return ['open', 'closed']
    if kind == 'menu':
        return ['key:' + c.get('key', '') for c in node.get('choices', [])] + ['invalid', 'silence']
    if kind == 'ai_gather':
        return (['matched'] if node.get('match') else []) + ['collected', 'incomplete']
    if kind == 'queue':
        return ['timeout', 'overflow']
    return []


# The designer shows the same names on the nodes.
PORT_LABELS = {
    'next': 'Next', 'open': 'Open', 'closed': 'Closed', 'invalid': 'Invalid input', 'matched': 'Match',
    'collected': 'Collected', 'incomplete': 'Incomplete', 'silence': 'Silence', 'timeout': 'Timeout',
    'overflow': 'Overflow',
}


def port_label(port):
    return 'Press ' + port[4:] if port.startswith('key:') else PORT_LABELS.get(port, port)


def spoken_choice(value):
    return value.strip().casefold().rstrip('.!?').rstrip()


def graph_errors(graph, queue_extensions=()):
    """Check all components. Converging branches are allowed."""
    nodes = {node['id']: node for node in graph}
    issues = []

    def issue(node, message):
        issues.append({'node': node['id'], 'message': message})

    if [node['id'] for node in graph if node['type'] == 'start'] != ['start']:
        issues.append({'node': 'start', 'message': 'Use exactly one Start node.'})
    for node in graph:
        kind, exits = node['type'], node['exits']
        if kind == 'ai_gather':
            for problem in gather_issues(node):
                issue(node, problem)
        elif kind == 'menu':
            choices = node.get('choices') or []
            if not node.get('ref') and not node.get('prompt', '').strip():
                issue(node, 'Choose a prompt sound or enter a prompt.')
            if not choices:
                issue(node, 'Add a menu choice.')
            digits = node.get('digits', 1)
            if not (is_int(digits, 1, 6) and is_int(node.get('attempts', 1), 1, 10)
                    and is_int(node.get('timeout', 5), 1, 30)):
                issue(node, 'Use 1–6 digits, 1–10 attempts and a timeout of 1–30 seconds.')
            keys, phrases = set(), set()
            for choice in choices:
                key = choice.get('key', '')
                phrase = spoken_choice(choice.get('speech', ''))
                if not DIGITS.fullmatch(key) or len(key) != digits or key in keys:
                    issue(node, 'Use unique choice keys that match the digit count.')
                if 'speech' in node.get('input', 'dtmf') and (not phrase or phrase in phrases):
                    issue(node, 'Each spoken choice needs a different phrase.')
                keys.add(key)
                phrases.add(phrase)
        elif kind == 'schedule':
            for key, limit in [('month', 12), ('day', 31)]:
                if not all(is_int(node.get(key + suffix, default), 1, limit)
                           for suffix, default in [('_from', 1), ('_to', limit)]):
                    issue(node, 'Use months from 1 to 12 and days from 1 to 31.')
        elif kind == 'number' and not E164.fullmatch(node.get('number', '')):
            issue(node, 'Use an international number beginning with +.')
        expected = ports(node)
        for port in expected:
            if exits.get(port) not in nodes:
                issue(node, 'Connect the "%s" exit.' % port_label(port))
        if set(exits) - set(expected):
            issue(node, 'Remove unused exits.')

    visited, stack = set(), set()

    def visit(key):
        if key in stack:
            issue(nodes[key], 'Break the loop. Use the menu attempt limit for retries.')
        if key in visited or key not in nodes:
            return
        visited.add(key)
        stack.add(key)
        for target in nodes[key]['exits'].values():
            visit(target)
        stack.remove(key)

    visit('start')
    for key in set(nodes) - visited:
        issue(nodes[key], 'This node cannot be reached from Start.')
        visit(key)
    # A queue owns one persistent state machine per call. Check every
    # possible continuation, including branches that merge before a queue.
    pending = [target for node in graph if node['type'] == 'queue' for target in node['exits'].values()]
    seen = set()
    while pending:
        key = pending.pop()
        if key in seen or key not in nodes:
            continue
        seen.add(key)
        if nodes[key]['type'] == 'queue' or key in queue_extensions:
            issue(nodes[key], 'A call can enter only one queue.')
        pending.extend(nodes[key]['exits'].values())
    return issues


def public_diagram(graph, layout):
    """Never include user-controlled labels, text, IDs or phone numbers."""
    ids = {n['id']: ('start' if n['type'] == 'start' else 'n%d' % i) for i, n in enumerate(graph)}
    result = []
    for node in graph:
        exits = {}
        for i, port in enumerate(ports(node)):
            label = 'choice %d' % (i + 1) if port.startswith('key:') else port
            exits[label] = ids[node['exits'][port]]
        result.append({'id': ids[node['id']], 'type': node['type'], 'exits': exits})
    return result, {ids[key]: coords for key, coords in layout.items()}
