"""Oduist PBX SIP bans. No Odoo dependencies or public listener."""
import asyncio
from collections import OrderedDict, deque
from configparser import ConfigParser
from ipaddress import IPv4Address
import json
import logging
import os
from pathlib import Path
import subprocess
import time
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request

if __package__:
    from .service_acl import Access, networks
else:
    from service_acl import Access, networks

LOG = logging.getLogger('oduist.firewall')
BAN_SET = 'oduist_pbx_ban4'
BLOCK_SET = 'oduist_pbx_deny4'
CACHE = Path('/var/lib/oduist-firewall/policy.json')
MAX_SOURCES = 8192
FAILURES = {'InvalidPassword', 'InvalidAccountID', 'ChallengeResponseFailed'}
USER = 'oduist-firewall'


def source(event):
    """Match only the direct transports covered by the INPUT rules."""
    if event.get('Service') != 'PJSIP':
        return None
    try:
        family, transport, remote, port = event.get('RemoteAddress', '').split('/')
        local_family, local_transport, local, listener = event.get('LocalAddress', '').split('/')
        if (family != 'IPV4' or (transport, listener) not in {
                ('UDP', '5060'), ('TCP', '5060'), ('TLS', '5061'), ('TCP', '5061')}
                or (local_family, local_transport) != (family, transport)
                or not port.isdecimal() or not 1 <= int(port) <= 65535):
            return None
        address = IPv4Address(remote)
        if (address == IPv4Address(local) or address.is_loopback or address.is_multicast
                or address.is_unspecified or address.is_reserved):
            return None
        return address
    except (ValueError, AttributeError):
        return None


class Policy:
    def __init__(self, env):
        self.threshold = int(env.get('SIP_MAX_FAILURES', 5))
        self.window = int(env.get('SIP_WINDOW_SECONDS', 60))
        self.duration = int(env.get('SIP_BAN_SECONDS', 3600))
        if not (1 <= self.threshold <= 100 and 1 <= self.window <= 3600
                and 1 <= self.duration <= 2147483):
            raise ValueError('Invalid SIP firewall limits')
        self.trusted = networks(env.get('SIP_TRUSTED_NETWORKS', ''))
        self.blocked = networks(env.get('SIP_BLOCKED_NETWORKS', ''))
        if any(a.overlaps(b) for a in self.trusted for b in self.blocked):
            raise ValueError('Blocked and trusted networks must not overlap.')
        self.failures = OrderedDict()
        self.reasons = OrderedDict()
        self.revision = ''

    def exempt(self, address):
        return any(address in net for net in self.trusted)

    def observe(self, event, now):
        kind = event.get('Event')
        if kind not in FAILURES and kind != 'SuccessfulAuth':
            return None
        address = source(event)
        if address is None or self.exempt(address):
            return None
        if kind == 'SuccessfulAuth':
            if event.get('UsingPassword') == '1':
                self.failures.pop(address, None)
            return None
        attempts = self.failures.pop(address, deque())
        while attempts and attempts[0] <= now - self.window:
            attempts.popleft()
        attempts.append(now)
        if len(attempts) >= self.threshold:
            return address
        if len(self.failures) >= MAX_SOURCES:
            self.failures.popitem(last=False)
        self.failures[address] = attempts
        return None


def ipset(*args):
    return subprocess.run(['ipset', *args], check=True, text=True,
                          stdout=subprocess.PIPE, timeout=5).stdout


def release_trusted(policy):
    # Timed entries survive container restarts. Honor new exemptions immediately.
    if policy.trusted:
        for line in ipset('save', BAN_SET).splitlines():
            fields = line.split()
            if fields[:2] == ['add', BAN_SET] and policy.exempt(IPv4Address(fields[2])):
                ipset('del', BAN_SET, fields[2], '-exist')


async def consume(client, policy):
    async for event in client.events():
        address = policy.observe(event, time.monotonic())
        if address is not None:
            try:
                await asyncio.to_thread(ipset, 'add', BAN_SET, str(address),
                                        'timeout', str(policy.duration), '-exist')
            except (OSError, subprocess.SubprocessError) as exc:
                # A full set must not restart the worker and lose all counters.
                LOG.warning('Could not ban %s (%s)', address, type(exc).__name__)
                continue
            policy.reasons[str(address)] = event['Event']
            if len(policy.reasons) > MAX_SOURCES:
                policy.reasons.popitem(last=False)
            LOG.warning('Banned %s for %ds (%s)', address, policy.duration, event['Event'])


def active_bans():
    result = {}
    for line in ipset('save', BAN_SET).splitlines():
        parts = line.split()
        if parts[:2] == ['add', BAN_SET]:
            ttl = int(parts[parts.index('timeout') + 1])
            if ttl > 0:
                result[str(IPv4Address(parts[2]))] = ttl
    return result


def replace_blocks(networks):
    # Build the replacement away from live traffic. Only parsed IPv4Network
    # objects can enter this batch. The previous set stays live on failure.
    stage = 'oduist_pbx_stage4'
    ipset('create', stage, 'hash:net', 'family', 'inet', '-exist')
    try:
        ipset('flush', stage)
        if networks:
            batch = ''.join(f'add {stage} {net}\n' for net in networks)
            subprocess.run(['ipset', 'restore'], text=True, input=batch, check=True, timeout=5)
        ipset('swap', stage, BLOCK_SET)
    finally:
        ipset('destroy', stage)


def apply_policy(policy, data, persist=True):
    revision = data['revision']
    if not isinstance(revision, str) or len(revision) != 32:
        raise ValueError('Invalid policy revision')
    values = data['policy']
    if set(values) != {'SIP_MAX_FAILURES', 'SIP_WINDOW_SECONDS', 'SIP_BAN_SECONDS',
                       'SIP_TRUSTED_NETWORKS', 'SIP_BLOCKED_NETWORKS'}:
        raise ValueError('Incomplete firewall policy')
    new = Policy(values)
    replace_blocks(new.blocked)
    release_trusted(new)
    if persist:
        tmp = CACHE.with_suffix('.tmp')
        tmp.write_text(json.dumps({'revision': revision, 'policy': values}))
        tmp.replace(CACHE)
    policy.threshold, policy.window, policy.duration = new.threshold, new.window, new.duration
    policy.trusted, policy.blocked = new.trusted, new.blocked
    policy.failures.clear()
    policy.revision = revision
    LOG.info('Applied firewall policy %s', revision)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def exchange(report):
    url = os.environ['ODOO_URL'].rstrip('/') + '/asterisk/api/firewall'
    request = Request(url, data=json.dumps(report).encode(), headers={
        'Content-Type': 'application/json', 'Authorization': 'Bearer ' + os.environ['AGENT_TOKEN'],
    })
    with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=6) as response:
        return json.loads(response.read(131072))


def sync(policy, connected, acl=None):
    bans = active_bans()
    started = time.monotonic()
    report = {'ami': connected, 'applied': policy.revision, 'total': len(bans),
              'bans': [{'ip': ip, 'ttl': bans[ip],
                        'reason': policy.reasons.get(ip, 'Authentication failure')}
                       for ip in sorted(bans)[:512]]}
    if acl:
        report['acl'] = acl.report()
    data = exchange(report)
    if data['revision'] != policy.revision:
        apply_policy(policy, data)
    if data['release']:
        current = active_bans()
        for value in data['release']:
            ip = str(IPv4Address(value))
            if ip in bans and ip in current and abs(
                    current[ip] - bans[ip] + time.monotonic() - started) <= 2:
                ipset('del', BAN_SET, ip, '-exist')
                LOG.info('Released %s', ip)

    if acl and data.get('acl'):
        try:
            acl.reconcile(data['acl'])
            acl.error = False
        except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
            acl.error = True
            LOG.warning('Service ACL pending (%s)', type(exc).__name__)


async def poll(client, policy, acl):
    while True:
        try:
            await asyncio.to_thread(sync, policy, client.is_connected, acl)
        except Exception as exc:
            LOG.warning('Firewall sync pending (%s)', type(exc).__name__)
        await asyncio.sleep(5)


async def health(client):
    marker = Path('/run/connected')
    while True:
        if client.is_connected:
            marker.touch()
        else:
            marker.unlink(missing_ok=True)
        await asyncio.sleep(2)


async def run():
    from ami import AMIClient

    config = ConfigParser(interpolation=None)
    config.read('/etc/asterisk/manager.conf')
    policy = Policy(os.environ)
    managed = bool(os.getenv('ODOO_URL') and os.getenv('AGENT_TOKEN'))
    if managed and CACHE.exists():
        try:
            apply_policy(policy, json.loads(CACHE.read_text()), persist=False)
        except (ValueError, KeyError, TypeError) as exc:
            # Keep the environment policy until Odoo sends a valid one.
            LOG.warning('Ignoring the cached firewall policy (%s)', type(exc).__name__)
    elif not managed:
        replace_blocks(policy.blocked)
    release_trusted(policy)
    client = AMIClient('127.0.0.1', 5038, USER, config[USER]['secret'], event_mask='security')
    workers = [client.run(), consume(client, policy), health(client)]
    if managed:
        acl = Access()
        try:
            acl.restore()
        except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
            LOG.warning('Service ACL restore pending (%s)', type(exc).__name__)
        workers.append(poll(client, policy, acl))
    await asyncio.gather(*workers)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run())
