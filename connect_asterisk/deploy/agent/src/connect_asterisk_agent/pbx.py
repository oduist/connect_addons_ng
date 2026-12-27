"""Oduist PBX entry point. This is the only process that owns the Asterisk CLI."""
import asyncio
import hashlib
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import subprocess
import tempfile
import time

from .capture import Capture
from .audio import InvalidAudio
from .config import AgentSettings
from .diagnostics import DiskUsage, peers
from .features import Features
from . import announcement, queue_status, supervision
from .sip import check_sources
from .dialplan import Snapshot, generate

LOG = logging.getLogger(__name__)
HOME = Path('/var/lib/connect-asterisk')
RUN = Path('/var/run/asterisk')
MAIL = Path('/var/spool/asterisk/voicemail')
CERT = Path('/etc/oduist/tls')
OUTDATED = 'Rejected: older than the active revision'
COMMANDS = {
    'ready': 'core waitfullybooted', 'version': 'core show version', 'calls': 'core show channels count',
    'sip': 'module reload res_pjsip.so', 'register': 'module reload res_pjsip_outbound_registration.so', 'plan': 'dialplan reload', 'music': 'moh reload',
    'queues': 'queue reload all', 'revision': 'dialplan show pbx-revision@pbx',
    'phones': 'pjsip show endpoints', 'members': 'queue show',
    'features': 'module reload features', 'parking': 'module reload res_parking.so',
    'codes': 'features show', 'slots': 'parking show',
    'transports': 'pjsip show transports',
    'registrations': 'pjsip show registrations', 'contacts': 'pjsip show contacts',
}


def cli(operation):
    result = subprocess.run(['asterisk', '-rx', COMMANDS[operation]],
                            capture_output=True, timeout=12, text=True, check=True)
    if ('No such command' in result.stdout or 'failed to reload' in result.stdout.lower()
            or "Unable to connect" in result.stdout):
        raise RuntimeError('Unavailable CLI operation')
    return result.stdout


def sip_tls(cert, nat):
    """SIP TLS is a separate opt-in from HTTPS/WSS termination."""
    pair = cert / 'sip'
    if not all((pair / name).is_file() for name in ('fullchain.pem', 'privkey.pem')):
        return ''
    ca = pair / 'ca.pem'
    if not ca.is_file():
        ca = Path('/etc/ssl/certs/ca-certificates.crt')
    return ('[transport-tls]\ntype=transport\nprotocol=tls\nbind=0.0.0.0:5061\n'
            'method=tlsv1_2\nverify_server=yes\nverify_client=no\nrequire_client_cert=no\n'
            f'cert_file={pair}/fullchain.pem\npriv_key_file={pair}/privkey.pem\n'
            f'ca_list_file={ca}\n' + nat)


def tls_available():
    return bool(re.search(r'Transport:\s+transport-tls\s+tls\s+', cli('transports'), re.I))


def bootstrap(settings):
    settings.ami_host = '127.0.0.1'
    settings.ami_port = 5038
    settings.ami_user = 'connect-agent'
    settings.ami_password = secrets.token_hex(32)
    (RUN / 'manager-local.conf').write_text(
        '[general]\nenabled=yes\nbindaddr=127.0.0.1\nport=5038\n'
        '[connect-agent]\nsecret=' + settings.ami_password + '\n'
        'read=call,dialplan,user,agent,system\nwrite=originate,call,reporting,agent\n')
    http = '[general]\nenabled=yes\nbindaddr=0.0.0.0\nbindport=8088\n'
    if (CERT / 'fullchain.pem').is_file():
        http += ('tlsenable=yes\ntlsbindaddr=0.0.0.0:8089\n'
                 'tlscertfile=/etc/oduist/tls/fullchain.pem\n'
                 'tlsprivatekey=/etc/oduist/tls/privkey.pem\n')
    (RUN / 'http-local.conf').write_text(http)
    nat = ''
    if os.getenv('PUBLIC_IP'):
        addr = ipaddress.IPv4Address(os.environ['PUBLIC_IP'])
        local = ipaddress.IPv4Network(os.environ['LOCAL_NET'])
        nat = f'local_net={local}\nexternal_signaling_address={addr}\nexternal_media_address={addr}\n'
    (RUN / 'nat.conf').write_text(nat)
    (RUN / 'nat-tcp.conf').write_text(nat)
    (RUN / 'sip-tls.conf').write_text(sip_tls(CERT, nat))
    MAIL.mkdir(exist_ok=True)
    if not (HOME / 'stable').exists():
        initial = HOME / 'initial'
        initial.mkdir(exist_ok=True)
        for name in ('extensions', 'pjsip', 'musiconhold', 'queues'):
            (initial / (name + '.conf')).write_text('; Waiting for the first publication\n')
        switch('stable', initial)
    # A power failure halfway through activation must boot the known-good revision.
    # Older revisions predate versioned feature files.
    Features().write(HOME / 'stable', missing_only=True)
    stable = (HOME / 'stable').resolve()
    switch('current', stable)
    # A killed activation never reached its own cleanup. These directories
    # hold SIP credentials and audio.
    for path in HOME.glob('revision-*'):
        if path.name != stable.name and path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)


def switch(name, path):
    link = HOME / (name + '.new')
    link.unlink(missing_ok=True)
    link.symlink_to(path.name)
    link.replace(HOME / name)


def reload_and_verify(path):
    for op in ('sip', 'register', 'music', 'queues', 'features', 'parking', 'plan'):
        cli(op)
    meta = path / 'checks.json'
    if not meta.exists():
        return
    checks = json.loads(meta.read_text())
    features = Features(**checks.get('features', {}))
    for _ in range(8):
        queues = cli('members') if checks['queues'] else ''
        if (f"revision-{checks['revision']})" in cli('revision')
                and features.matches(cli('codes'), cli('slots'))
                and set(checks['peers']) <= set(re.findall(
                    r'Endpoint:\s+([^/\s]+)', cli('phones')))
                and all(f'q{n} ' in queues for n in checks['queues'])):
            return
        time.sleep(0.35)
    raise RuntimeError('Asterisk did not load the requested configuration')


class Publisher:
    def __init__(self):
        self.blocked = (HOME / 'blocked').exists()
        self.stopping = False
        self.status = 'Recovery required' if self.blocked else 'Ready'
        self.revision = 0
        self.switching = False
        self.disk = DiskUsage(HOME, MAIL.parent)
        self.capture = Capture()
        self.session = secrets.token_hex(16)
        self.announcements = {}
        self.next_announcement = 0.0
        self.warming_until = time.monotonic() + 20
        meta = HOME / 'stable' / 'checks.json'
        if meta.exists():
            checks = json.loads(meta.read_text())
            self.revision = checks['revision']
            self.announcements = checks.get('announcements', {})

    def event_revision(self):
        return 0 if self.switching or self.blocked else self.revision

    def apply(self, payload, digest):
        if self.blocked:
            return
        if hashlib.sha256(payload.encode()).hexdigest() != digest:
            raise ValueError('Snapshot mismatch')
        spec = Snapshot.model_validate_json(payload)
        if spec.revision == self.revision:
            return
        if spec.revision < self.revision:
            # An Odoo database restored or replaced behind this PBX restarts
            # its numbering. Report it, or the publication waits forever.
            self.status = OUTDATED
            return
        if not re.search(r'^0 active channels', cli('calls'), re.M):
            self.status = 'Waiting for idle PBX'
            return
        if 'Asterisk 24.' not in cli('version'):
            raise RuntimeError('Unsupported Asterisk version')
        if (any(p.transport == 'tls' for p in spec.trunks + [p for d in spec.destinations for p in d.peers])
                and not tls_available()):
            raise RuntimeError('SIP TLS transport is unavailable')
        if len(spec.trunks) > 1:
            check_sources(spec.trunks)
        previous = (HOME / 'stable').resolve()
        staging = Path(tempfile.mkdtemp(dir=HOME, prefix='revision-'))
        try:
            generate(spec, staging)
            # Decoding can take seconds. Never switch over a call that began during staging.
            if not re.search(r'^0 active channels', cli('calls'), re.M):
                self.status = 'Waiting for idle PBX'
                return
            checks = {
                'revision': spec.revision,
                'features': spec.features.model_dump(),
                'supervision': supervision.permissions(spec),
                'announcements': announcement.permissions(spec),
                'peers': [p.login for d in spec.destinations for p in d.peers]
                         + [f'provider-{t.id}' for t in spec.trunks],
                'registrations': [f'provider-{t.id}' for t in spec.trunks if t.registration],
                'queues': [d.number for d in spec.destinations if d.kind == 'queue'],
            }
            (staging / 'checks.json').write_text(json.dumps(checks))
            self.switching = True
            switch('current', staging)
            try:
                reload_and_verify(staging)
                switch('stable', staging)
            except Exception:
                switch('current', previous)
                try:
                    reload_and_verify(previous)
                except Exception:
                    self.blocked = True
                    (HOME / 'blocked').touch()
                raise
            self.revision = spec.revision
            self.announcements = checks['announcements']
            self.status = 'Applied'
            self.warming_until = time.monotonic() + 20
        finally:
            self.switching = False
            if staging != (HOME / 'stable').resolve():
                shutil.rmtree(staging, ignore_errors=True)
        if previous.name.startswith('revision-'):
            shutil.rmtree(previous, ignore_errors=True)

    def observe_peers(self, contacts, registrations):
        readings = peers(HOME / 'stable', contacts, registrations)
        if readings is not None and time.monotonic() < self.warming_until:
            # PJSIP creates registration objects before the first REGISTER succeeds.
            if any(r['state'] == 'unregistered' for r in readings):
                return None
            self.warming_until = 0
        return readings

    async def sync(self, odoo, revision, ami=None):
        if revision == self.revision and self.status == OUTDATED:
            # The matching Odoo database is back.
            self.status = 'Applied'
        if revision and revision != self.revision and not self.blocked:
            try:
                data = await odoo.get('/asterisk/api/pbx')
                await asyncio.to_thread(self.apply, data['snapshot'], data['digest'])
            except InvalidAudio:
                self.status = 'Rejected: invalid or overlong sound file'
            except Exception as exc:
                # Validation errors can contain credentials. Never echo the input.
                self.status = 'Recovery required' if self.blocked else 'Rejected: ' + type(exc).__name__
                LOG.error('PBX update failed (%s)', self.status)
        contacts = await asyncio.to_thread(cli, 'contacts')
        registrations = await asyncio.to_thread(cli, 'registrations')
        queues = await queue_status.observe(ami)
        calls = await asyncio.to_thread(cli, 'calls')
        nonce = None
        if (self.announcements and ami and ami.is_connected and not self.blocked and not self.stopping
                and time.monotonic() >= self.next_announcement
                and re.search(r'^0 active channels', calls, re.M) and not odoo.outbox_depth()):
            nonce = secrets.token_hex(16)
        reply = await odoo.post('/asterisk/webhook/pbx', {
            'capabilities': ['applications', 'announcements'],
            'announcement_session': self.session, 'announcement_nonce': nonce,
            'queue_status': queues,
            'revision': self.revision, 'status': self.status,
            'free_mb': shutil.disk_usage(HOME).free // (1024 * 1024),
            'media_free_mb': shutil.disk_usage(MAIL).free // (1024 * 1024),
            'pending': odoo.outbox_depth(), 'sip_tls': await asyncio.to_thread(tls_available),
            'contacts': contacts, 'registrations': registrations,
            'peers': self.observe_peers(contacts, registrations),
            'disk': await asyncio.to_thread(self.disk.sample),
            'calls': calls,
            'queues': re.sub(r'\x1b\[[0-9;]*m', '', await asyncio.to_thread(cli, 'members')),
        })
        self.capture.offer(odoo, reply)
        if isinstance(reply, dict):
            if nonce and reply.get('announcement') and not self.stopping:
                try:
                    await announcement.deliver(ami, odoo, self.announcements, reply['announcement'], nonce)
                finally:
                    # Measure from the end of the AMI request, independently of server time.
                    self.next_announcement = time.monotonic() + 30
            await queue_status.reconcile(ami, queues, reply.get('queue_pauses'))


async def voicemail_worker(odoo):
    while True:
        # Record() is capped at 120 seconds. Retry independently of AMI.
        for path in MAIL.glob('*.wav'):
            try:
                if not re.fullmatch(r'[0-9]+-[a-zA-Z0-9.-]+\.wav', path.name):
                    continue
                if time.time() - path.stat().st_mtime < 5 or any(
                        fd.resolve() == path for fd in Path('/proc').glob('[0-9]*/fd/*')
                        if fd.is_symlink()):
                    continue
                if path.stat().st_size > 44:
                    await odoo.put_file('/asterisk/webhook/voicemail/' + path.name, path.read_bytes())
                path.unlink()
            except Exception as exc:
                LOG.warning('Voicemail pending (%s)', type(exc).__name__)
        await asyncio.sleep(5)


async def supervise(settings):
    from .__main__ import run, shutdown_event

    stop = shutdown_event()
    bootstrap(settings)
    server = await asyncio.create_subprocess_exec('asterisk', '-f', '-g')

    async def start_agent():
        for _ in range(60):
            if stop.is_set():
                return
            try:
                if 'fully booted' in await asyncio.to_thread(cli, 'ready'):
                    break
            except (subprocess.SubprocessError, RuntimeError):
                pass
            await asyncio.sleep(0.5)
        else:
            raise RuntimeError('Asterisk startup failed')
        await run(settings, stop)

    agent = asyncio.create_task(start_agent())
    waiter = asyncio.create_task(server.wait())
    try:
        done, _ = await asyncio.wait([agent, waiter], return_when=asyncio.FIRST_COMPLETED)
        # In a shared process group Tini may also signal Asterisk directly.
        if waiter in done and not stop.is_set():
            raise RuntimeError('Asterisk stopped unexpectedly')
        await agent
    finally:
        if server.returncode is None:
            server.send_signal(signal.SIGTERM)
            await server.wait()
        if not agent.done():
            stop.set()
            await asyncio.gather(agent, return_exceptions=True)


if __name__ == '__main__':
    os.umask(0o077)
    settings = AgentSettings()
    if not settings.managed_pbx or len(settings.agent_token) < 24:
        raise SystemExit('Oduist PBX requires managed mode and a configured token')
    from .__main__ import setup_logging
    setup_logging(settings.log_level)
    asyncio.run(supervise(settings))
