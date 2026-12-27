"""Checked SDK operations for BYOC. Raw callback URLs never leave the request (ADR-122)."""

from ipaddress import IPv4Address
import re
from urllib.parse import urlsplit

from odoo.exceptions import UserError, ValidationError

from .sip_access_list import stored_network
from .twilio_api import read_pages, request, valid_sid

KINDS = {
    'policy': ('NY', 'Connection policy'),
    'trunk': ('BY', 'BYOC trunk'),
    'domain': ('SD', 'Termination SIP domain'),
    'ip': ('IL', 'Interconnect IP record'),
    'mapping': ('IB', 'Interconnect source mapping'),
}
ACTIONS = {'save': 'Create or update', 'add': 'Add target', 'edit': 'Edit target', 'remove': 'Remove target',
           'activate': 'Use for outbound calls', 'deactivate': 'Return to default routing', 'retire': 'Delete in Twilio'}
CALLBACKS = ('voice_url', 'voice_method', 'voice_fallback_url', 'voice_fallback_method',
             'status_callback_url', 'status_callback_method')
INVALID = 'Twilio returned unexpected carrier routing data. Check the original account and dependencies.'


def checked(value, prefix):
    if not valid_sid(value, prefix):
        raise ValidationError('Check the %s SID in the active Twilio account.' % prefix)
    return value


def text(value, limit=64):
    value = (value or '').strip() if isinstance(value, str) else ''
    if not value or len(value) > limit or not value.isprintable():
        raise ValidationError('Use a display name of up to %s printable characters.' % limit)
    return value


def sip_uri(value):
    """Use host[:port] with an optional transport, without credentials or headers."""
    match = re.fullmatch(r'sip:([a-zA-Z0-9.-]{1,253})(?::([0-9]{1,5}))?(;transport=(?:tls|udp|tcp))?', value or '')
    if not match or match[2] and not 1 <= int(match[2]) <= 65535:
        raise ValidationError('Enter sip:carrier.example.org:5061;transport=tls without a user, password or headers.')
    host = match[1]
    if re.fullmatch(r'[0-9.]+', host):
        try:
            IPv4Address(host)
        except ValueError:
            raise ValidationError('Enter a valid carrier IPv4 address.') from None
    elif ('.' not in host or any(not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?', item)
                                 for item in host.split('.'))):
        raise ValidationError('Enter the complete carrier host name.')
    return value.lower()


def stored_uri(value):
    """Show a URI saved outside Connect as it is, except for a password."""
    if not isinstance(value, str) or not value.isprintable() or not re.match('sips?:.', value, re.I):
        raise UserError(INVALID)
    try:
        return sip_uri(value)
    except ValidationError:
        return re.sub(r'^(sips?:[^:@]*):.*@', r'\1@', value, flags=re.I)


def target(name, uri, priority, weight, enabled, *, limit=64, uri_check=sip_uri):
    if (type(priority) is not int or not 0 <= priority <= 65535 or type(weight) is not int
            or not 1 <= weight <= 65535 or type(enabled) is not bool):
        raise ValidationError('Use priority 0–65535 and weight 1–65535. Check the enabled flag.')
    return {'friendly_name': text(name, limit), 'target': uri_check(uri), 'priority': priority, 'weight': weight,
            'enabled': enabled}


def target_label(item):
    return '%s · %s · priority %s · weight %s · %s' % (item['friendly_name'], item['target'],
                                                       item['priority'], item['weight'],
                                                       'enabled' if item['enabled'] else 'disabled')


def callback_hosts(data):
    names = []
    for key in ('voice_url', 'voice_fallback_url', 'status_callback_url'):
        if data.get(key):
            try:
                host = urlsplit(data[key]).hostname
            except ValueError:
                host = None
            names.append('%s · %s' % (key, host or 'configured'))
    return '\n'.join(names) or 'No callback URLs'


class ByocAPI:
    def __init__(self, client, account):
        self.account = account
        # The Voice product uses an unqualified US1 origin.
        client.region = client.edge = None
        self.client = client
        self.voice = client.voice.v1

    def resource(self, kind):
        if kind == 'domain':
            return self.client.sip.domains
        attr = {'policy': 'connection_policies', 'trunk': 'byoc_trunks', 'ip': 'ip_records',
                'mapping': 'source_ip_mappings'}[kind]
        return getattr(self.voice, attr)

    def identify(self, item, kind, expected=None):
        prefix = 'NE' if kind == 'target' else KINDS[kind][0]
        if (not item or not valid_sid(item.sid, prefix) or expected and item.sid != expected
                or kind != 'mapping' and item.account_sid != self.account):
            raise UserError(INVALID)
        return item.sid

    def _target(self, row, parent, expected=None):
        self.identify(row, 'target', expected)
        if row.connection_policy_sid != parent:
            raise UserError(INVALID)
        # Targets created outside Connect can have longer labels, SIP users or other URI parameters.
        return target(row.friendly_name or row.sid, row.target, row.priority, row.weight, row.enabled, limit=255,
                      uri_check=stored_uri)

    def targets(self, sid):
        items = {}
        for row in read_pages(self.voice.connection_policies(sid).targets, 'policy targets'):
            if row.sid in items:
                raise UserError(INVALID)
            items[row.sid] = self._target(row, sid)
        return items

    def get_target(self, policy, sid):
        child = self.voice.connection_policies(checked(policy, 'NY')).targets(checked(sid, 'NE'))
        return self._target(request('policy target', child.fetch), policy, sid)

    @staticmethod
    def name(row, kind):
        """Twilio does not require a friendly name. One unnamed resource must not hide the others."""
        return text(row.friendly_name or kind == 'domain' and row.domain_name or row.sid, 255)

    def normalize(self, row, kind):
        if kind == 'mapping':
            return {'ip_record_sid': checked(row.ip_record_sid, 'IL'), 'sip_domain_sid': checked(row.sip_domain_sid, 'SD')}
        result = {'friendly_name': self.name(row, kind)}
        if kind == 'trunk':
            if type(row.cnam_lookup_enabled) is not bool:
                raise UserError(INVALID)
            result.update(cnam_lookup_enabled=row.cnam_lookup_enabled,
                          connection_policy_sid=checked(row.connection_policy_sid, 'NY') if row.connection_policy_sid else '',
                          from_domain_sid=checked(row.from_domain_sid, 'SD') if row.from_domain_sid else '')
            for name in CALLBACKS:
                result[name] = getattr(row, name) or ''
        elif kind == 'ip':
            try:
                net = stored_network(row.ip_address, row.cidr_prefix_length)
            except ValueError:
                raise UserError(INVALID) from None
            result.update(ip_address=str(net.network_address), cidr_prefix_length=net.prefixlen)
        elif kind == 'domain':
            if (not valid_sid(row.byoc_trunk_sid, 'BY') or row.sip_registration or row.emergency_calling_enabled
                    or type(row.secure) is not bool or not re.fullmatch(
                        r'[a-z0-9][a-z0-9-]{0,62}\.sip\.twilio\.com', row.domain_name or '')):
                raise ValidationError('Use a dedicated BYOC termination domain without employee or emergency settings.')
            result.update(domain_name=row.domain_name, byoc_trunk_sid=row.byoc_trunk_sid,
                          secure=row.secure, sip_registration=False)
        return result

    def get(self, kind, sid, *, allow_missing=False):
        resource = self.resource(kind)(checked(sid, KINDS[kind][0]))
        row = request(KINDS[kind][1], resource.fetch, allow_missing=allow_missing)
        if allow_missing and row is None:
            return None
        self.identify(row, kind, sid)
        data = self.normalize(row, kind)
        if kind == 'policy':
            data['targets'] = self.targets(sid)
        elif kind == 'mapping':
            # This response omits AccountSid. Verify both scoped parents.
            self.get('ip', data['ip_record_sid'])
            self.get('domain', data['sip_domain_sid'])
        return data

    def directory(self, kind):
        result = {}
        for row in read_pages(self.resource(kind), KINDS[kind][1]):
            sid = self.identify(row, kind)
            if sid in result:
                raise UserError(INVALID)
            if kind == 'domain':
                if not row.byoc_trunk_sid:
                    continue
                result[sid] = {'byoc_trunk_sid': checked(row.byoc_trunk_sid, 'BY'),
                               'friendly_name': self.name(row, kind)}
            elif kind == 'policy':
                result[sid] = {'friendly_name': self.name(row, kind)}
            else:
                result[sid] = self.normalize(row, kind)
        return result

    def submit(self, kind, sid, op, child, body):
        api = self.resource(kind)
        if op in ('add', 'edit', 'remove'):
            members = api(sid).targets
            if op == 'remove':
                if not request('removing BYOC target', members(child).delete):
                    raise UserError(INVALID)
                return {'sid': sid}
            action = members(child).update if child else members.create
            row = request('publishing BYOC target', action, **body)
            if self._target(row, sid, child) != body:
                raise UserError(INVALID)
            return {'sid': sid, 'child': row.sid}
        if op == 'retire':
            if not request('removing BYOC resource', api(sid).delete):
                raise UserError(INVALID)
            return {'sid': sid}
        action = api(sid).update if sid else api.create
        row = request('publishing BYOC resource', action, **body)
        return {'sid': self.identify(row, kind, sid)}
