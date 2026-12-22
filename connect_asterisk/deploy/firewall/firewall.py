"""Oduist PBX SIP bans. No Odoo dependencies or public listener."""
import asyncio
from collections import OrderedDict, deque
from configparser import ConfigParser
from ipaddress import IPv4Address, IPv4Network
import logging
import os
from pathlib import Path
import subprocess
import time

LOG = logging.getLogger('oduist.firewall')
BAN_SET = 'oduist_pbx_ban4'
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
        if (family != 'IPV4' or transport not in ('UDP', 'TCP')
                or (local_family, local_transport, listener) != (family, transport, '5060')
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
        self.trusted = tuple(IPv4Network(s.strip()) for s in
                             env.get('SIP_TRUSTED_NETWORKS', '').split(',') if s.strip())
        self.failures = OrderedDict()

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
            await asyncio.to_thread(ipset, 'add', BAN_SET, str(address),
                                    'timeout', str(policy.duration), '-exist')
            LOG.warning('Banned %s for %ds (%s)', address, policy.duration, event['Event'])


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
    release_trusted(policy)
    client = AMIClient('127.0.0.1', 5038, USER, config[USER]['secret'], event_mask='security')
    await asyncio.gather(client.run(), consume(client, policy), health(client))


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run())
