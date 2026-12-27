"""Fixed IPv4 listeners with a kernel-enforced rollback deadline."""
from ipaddress import IPv4Network, collapse_addresses
import json
from pathlib import Path
import re
import secrets
import subprocess
import time

# Service name, UI description, protocol and destination port (or range).
SERVICES = {
    'sip': ('SIP', (('udp', '5060'), ('tcp', '5060'))),
    'tls': ('SIP TLS', (('tcp', '5061'),)),
    'ws': ('WebSocket', (('tcp', '8088'),)),
    'wss': ('Secure WebSocket', (('tcp', '8089'),)),
    'rtp': ('RTP media', (('udp', '10000-10199'),)),
    'agent': ('Agent HTTP', (('tcp', '8082'),)),
}
TRIAL_SECONDS = 120
CACHE = Path('/var/lib/oduist-firewall/access.json')
TOKEN = re.compile(r'[0-9a-f]{32}')


def networks(text):
    if not isinstance(text, str) or len(text) > 8192:
        raise ValueError('Enter up to 256 IPv4 addresses or networks.')
    result = set()
    for entry in text.replace(',', '\n').splitlines():
        if not entry.strip():
            continue
        net = IPv4Network(entry.strip())
        if (len(result) >= 256 or net.prefixlen == 0 or net.network_address.is_unspecified
                or net.overlaps(IPv4Network('127.0.0.0/8'))
                or net.network_address.is_multicast or net.network_address.is_reserved):
            raise ValueError('Use up to 256 unicast IPv4 networks outside loopback.')
        result.add(net)
    return tuple(sorted(result))


def normalize(rules):
    if not isinstance(rules, dict) or set(rules) - SERVICES.keys():
        raise ValueError('Only known PBX services can be restricted.')
    result = {}
    for key in SERVICES:
        allowed = list(collapse_addresses(networks(rules.get(key, ''))))
        if allowed:
            result[key] = '\n'.join(map(str, allowed))
    return result


def _drops(rules):
    for key, text in normalize(rules).items():
        sources = ', '.join(text.splitlines())
        for transport, port in SERVICES[key][1]:
            yield f'  {transport} dport {port} ip saddr != {{ {sources} }} counter drop'


def render(confirmed, candidate=None, seconds=0):
    """Replace our table atomically. Never flush the host's ruleset."""
    lines = ['add table ip oduist_acl', 'delete table ip oduist_acl',
             'table ip oduist_acl {']
    if candidate is not None:
        if type(seconds) is not int or not 1 <= seconds <= TRIAL_SECONDS:
            raise ValueError('Invalid trial duration')
        lines.extend([
            ' set trial {', '  type inet_proto', '  flags timeout',
            f'  elements = {{ tcp timeout {seconds}s, udp timeout {seconds}s }}', ' }',
            ' chain candidate {', *_drops(candidate), ' }',
        ])
    lines.extend([' chain incoming {', '  type filter hook input priority -5; policy accept;',
                  '  iifname "lo" return'])
    if candidate is not None:
        # goto, not jump. A permitted trial packet skips the fallback chain.
        lines.append('  ip protocol @trial goto candidate')
    lines.extend([*_drops(confirmed), ' }', '}', ''])
    return '\n'.join(lines)


def install(confirmed, candidate=None, seconds=0):
    subprocess.run(['nft', '-f', '-'], input=render(confirmed, candidate, seconds),
                   text=True, timeout=5, check=True, capture_output=True)


class Access:
    def __init__(self):
        self.session = secrets.token_hex(16)
        self.revision = ''
        self.rules = {}
        self.trial = ''
        self.proposal = {}
        self.deadline = 0
        self.error = False
        self.installed = False

    def restore(self):
        if CACHE.exists():
            current = json.loads(CACHE.read_text())
            self.revision = current['id']
            self.rules = normalize(current['rules'])
        install(self.rules)
        self.installed = True

    def report(self):
        return {'session': self.session, 'active': self.revision,
                'trial': self.trial if time.monotonic() < self.deadline else '',
                'error': self.error or not self.installed}

    def _save(self, revision, rules):
        tmp = CACHE.with_suffix('.tmp')
        tmp.write_text(json.dumps({'id': revision, 'rules': rules}))
        install(rules)
        try:
            tmp.replace(CACHE)
        except OSError:
            install(self.rules)
            raise
        self.rules, self.revision, self.trial = rules, revision, ''

    def reconcile(self, command):
        unreadable = False
        if not self.installed:
            try:
                self.restore()
            except (ValueError, KeyError, TypeError):
                # Replace a damaged cache with the confirmed policy from Odoo.
                unreadable = True
        identifier = command['id']
        rules = normalize(command['rules'])
        if identifier or rules:
            if not TOKEN.fullmatch(identifier):
                raise ValueError('Invalid service policy revision')
        if unreadable or (identifier, rules) != (self.revision, self.rules):
            # Recover the last confirmed state on a new or restored worker.
            self._save(identifier, rules)
            self.installed = True
        trial = command.get('test')
        if not trial or trial['session'] != self.session:
            if self.trial:
                install(self.rules)
                self.trial = ''
            return
        token = trial['id']
        if not TOKEN.fullmatch(token):
            raise ValueError('Invalid trial ID')
        candidate = normalize(trial['rules'])
        seconds = min(TRIAL_SECONDS, int(trial['expires'] - time.time()))
        if seconds < 1:
            return
        if trial['commit']:
            if (self.trial == token and candidate == self.proposal
                    and time.monotonic() < self.deadline):
                self._save(token, candidate)
            return
        if self.trial != token:
            self.deadline = time.monotonic() + seconds
            install(self.rules, candidate, seconds)
            self.proposal = candidate
            self.trial = token
