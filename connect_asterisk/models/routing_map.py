"""A read-only projection of a single route. Do not send the PBX snapshot to the client."""
from datetime import timedelta
import json
import re
import time

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from .application import OPERATIONS
from .features import DEFAULTS
from .pbx import EXT, TRUNK, VERSION, require_admin


KINDS = {'user': 'Employee', 'queue': 'Queue', 'ivr': 'Voice menu',
         'conference': 'Conference', 'mailbox': 'Voicemail', 'application': 'Application'}


def node(kind, title, caption='', via='', **extra):
    return dict(kind=kind, title=title, caption=caption, via=via, details=[], children=[], **extra)


def stop(reason, via=''):
    return node('stop', 'End call', reason, via)


def matches(rule, digits):
    prefix = rule['match']
    return (digits.startswith(prefix) and (not rule['length'] or len(digits.lstrip('+')) == rule['length'])
            and bool(re.fullmatch(r'[0-9]*', digits[len(prefix):])))


class RouteMap:
    """Build only visible branches, preserving the published sequence and shared ingress."""

    def __init__(self, spec, providers, extensions):
        self.trunks = {t['id']: t for t in spec['trunks']}
        self.providers = providers
        self.extensions = extensions
        self.plan = {d['number']: d for d in spec['destinations']}
        self.routes = spec['routes']
        self.codes = dict(DEFAULTS, **spec.get('features', {}))
        self.now = int(time.time())
        self.remaining = 80

    def provider(self, key):
        return self.providers.get(key) or f'Provider {key}'

    def extension(self, number):
        name = self.extensions.get(number)
        return f'{number} · {name}' if name else number

    def ingress(self, key):
        return self.trunks[key].get('ingress') or key

    def inputs(self, direction, provider):
        if direction == 'dial':
            return sorted(self.plan)
        return list(dict.fromkeys(r['match'] for r in self.routes if r['direction'] == 'in'
                                  and self.ingress(r['trunk']) == provider and r['match']))

    def destination(self, number, via='', depth=0, timeout=None, cascade=False):
        if not number or number not in self.plan:
            return stop('No destination', via)
        d = self.plan[number]
        kind = d['kind']
        result = node(kind, self.extension(number), KINDS[kind], via, number=number)
        children, details = result['children'], result['details']
        self.remaining -= 1
        if depth >= 7 or self.remaining < 1:
            result['truncated'] = True
            return result
        if kind in ('user', 'queue'):
            result['caption'] += f" · {timeout or d['timeout']} s"
        if kind == 'user':
            details.append(('Phones', str(len(d['peers']))))
        if kind == 'queue':
            details += [('Strategy', d['strategy']), ('Ring each', f"{d['ring']} s"),
                        ('Members', ', '.join(self.extension(n) for n in d['members']))]
            if d.get('callback'):
                details.append(('Callbacks', self.extension(d['callback'])))
        if cascade:
            details.append(('Unanswered', 'Continue with the next matching rule'))
            return result
        if kind == 'user' and d.get('mobile'):
            mobile = d['mobile']
            route = self.routes[mobile['route']]
            mobile_node = node('mobile', 'Approved mobile', self.provider(route['trunk']), 'Phones unanswered')
            mobile_node['details'].append(('Ring for', f"{mobile['timeout']} s"))
            if route.get('backup'):
                mobile_node['details'].append(('Backup', self.provider(route['backup'])))
            details.append(('Forwarding', 'Try the mobile first, then use the original phone result'))
            children.append(mobile_node)
        if kind == 'ivr':
            details.append(('Attempts', str(d.get('attempts', 2))))
            grouped = {}
            for key, target in sorted(d['choices'].items()):
                grouped.setdefault(target, []).append(key)
            for target, keys in grouped.items():
                if self.remaining < 1:
                    result['truncated'] = True
                    break
                label = ', '.join(keys)
                children.append(self.destination(target, 'Key ' + label, depth + 1))
        if kind == 'conference':
            details.append(('PIN required', 'Yes' if d.get('pin') else 'No'))
        if kind == 'application':
            for index, step in enumerate(d['steps'], start=1):
                op = step['op']
                label = dict(OPERATIONS)[op]
                if op in ('music', 'wait'):
                    label += f" · {step['seconds']} s"
                if op == 'prefix':
                    label += ' ' + step['value']
                details.append((str(index), label))
                if step.get('target'):
                    via = 'Caller ' + step['value'] + '…' if op == 'prefix' else 'Continue'
                    children.append(self.destination(step['target'], via, depth + 1))
                if op == 'hangup':
                    children.append(stop('Application finished', 'Continue'))
            return result
        edges = [('busy', 'Busy'), ('unavailable', 'Empty' if kind == 'queue' else 'Unavailable'),
                 ('escalation', f"After {d.get('rounds')} rounds"),
                 ('fallback', {'queue': 'Timeout', 'ivr': 'No choice'}.get(kind, 'No answer'))]
        for field, label in edges:
            if d.get(field):
                children.append(self.destination(d[field], label, depth + 1))
        return result

    def incoming(self, provider, digits):
        if not provider:
            return None
        root = node('provider', self.provider(provider), digits or 'Other numbers')
        root['details'].append(('DID source', self.trunks[provider].get('did_source', 'request')))
        cursor, via, hops = root, 'Incoming', 0
        for i, r in enumerate(self.routes, start=1):
            if (r['direction'] != 'in' or self.ingress(r['trunk']) != provider
                    or r['match'] and r['match'] != digits):
                continue
            if self.remaining <= 0 or hops >= 8:
                cursor['truncated'] = True
                return root
            rule = node('rule', f'Rule {i}', r['match'] or 'All numbers', via)
            cursor['children'].append(rule)
            rule['details'] += [('Provider', self.provider(r['trunk']))]
            for field, label in [('notice', 'Supervision notice'), ('greeting', 'Greeting'), ('survey', 'Survey')]:
                if r.get(field):
                    rule['details'].append((label, 'Enabled'))
            opened = True
            if r.get('closed'):
                opened = any(a <= self.now < b for a, b in r.get('windows', []))
                rule['details'].append(('Schedule at refresh', 'Open' if opened else 'Closed'))
            target = self.destination(r['target'], 'Open' if r.get('closed') else 'Route to',
                                      timeout=r.get('timeout'), cascade=r.get('cascade'))
            target['inactive'] = not opened
            rule['children'].append(target)
            if r.get('closed'):
                closed = self.destination(r['closed'], 'Closed')
                closed['inactive'] = opened
                rule['children'].append(closed)
            if not r.get('cascade'):
                return root
            hops += 1
            cursor, via = target, 'Unanswered'
        cursor['children'].append(stop('No matching rule', via))
        return root

    def dial(self, digits):
        if not digits:
            return None
        if digits in self.plan:
            return self.destination(digits)
        if digits in ('*43', self.codes['pickup']):
            return node('feature', digits, 'Echo test' if digits == '*43' else 'Group pickup')
        first = self.codes['park']
        if digits in {str(n) for n in range(first, first + self.codes['slots'] + 1)}:
            return node('feature', digits, 'Park call' if digits == str(first) else 'Retrieve parked call')
        root = node('dial', digits, 'Dialed number')
        if not re.fullmatch(r'[+]?[0-9]{1,20}', digits) or len(digits) < 2:
            root['children'].append(stop('No matching extension'))
            return root
        for i, r in enumerate(self.routes, start=1):
            if r['direction'] != 'out' or not matches(r, digits):
                continue
            target = r['prepend'] + digits[r['strip']:]
            rule = node('rule', f'Rule {i}', 'Outbound', 'First match')
            root['children'].append(rule)
            rule['details'] += [('Prefix', r['match'] or 'Any digits'), ('Digits', str(r['length'] or 'Any')),
                                ('Strip', str(r['strip'])), ('Prepend', r['prepend'] or 'None')]
            if r.get('notice'):
                rule['details'].append(('Supervision notice', 'Enabled'))
            if r.get('announcement'):
                rule['details'].append(('Voice announcements', 'Enabled'))
            if not target:
                rule['children'].append(stop('Empty destination'))
                return root
            primary = node('provider', self.provider(r['trunk']), target, 'Send to')
            rule['children'].append(primary)
            if r.get('backup'):
                primary['children'].append(node('provider', self.provider(r['backup']), target, 'Unavailable or congested'))
            return root
        root['children'].append(stop('No matching rule'))
        return root


class Route(models.Model):
    _inherit = 'connect.asterisk.route'

    @api.model
    def routing_map(self, source='applied', direction='in', provider=None, digits=None):
        require_admin(self.env)
        if (source not in ('draft', 'applied') or direction not in ('in', 'dial')
                or (provider is not None and type(provider) is not int)
                or (digits is not None and (not isinstance(digits, str) or not re.fullmatch(
                    r'(?:[+]?[0-9]{1,20}|[*#][*#0-9]{1,6})?', digits)))):
            raise ValidationError('Check the map selection and dialed number.')
        s = self.env['connect.settings'].search([], limit=1)
        s._check_managed()
        rev = self.env[VERSION].browse(s.asterisk_pbx_applied).exists() if s.asterisk_pbx_applied else None
        report = dict(revision=rev.id if rev else False, pending=bool(
            s.asterisk_pbx_revision_id and s.asterisk_pbx_revision_id.id != s.asterisk_pbx_applied),
                      fresh=bool(s.asterisk_health_seen and
                                 s.asterisk_health_seen >= fields.Datetime.now() - timedelta(seconds=90)),
                      providers=[], inputs=[], digits='', provider=None, root=None)
        if source == 'draft':
            try:
                spec, _, _ = s._pbx_snapshot(include_media=False)
            except ValidationError as exc:
                return dict(report, problem=str(exc))
        elif rev:
            spec = json.loads(rev.snapshot)
        else:
            return report
        providers = {t.id: t.name for t in self.env[TRUNK].with_context(active_test=False).search([])}
        names = {d.number: d.name for d in self.env[EXT].search([])}
        graph = RouteMap(spec, providers, names)
        choices = [key for key, t in graph.trunks.items() if not t.get('ingress')]
        if provider not in choices:
            provider = choices[0] if choices else None
        inputs = graph.inputs(direction, provider)
        if digits is None:
            digits = inputs[0] if inputs else ''
        root = graph.incoming(provider, digits) if direction == 'in' else graph.dial(digits)
        return dict(report, providers=[dict(id=k, name=graph.provider(k)) for k in choices],
                    provider=provider, inputs=inputs, digits=digits, root=root)
