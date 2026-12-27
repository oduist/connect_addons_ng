"""Managed image contract. No live Asterisk or Odoo required."""
import asyncio
import hashlib
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from connect_asterisk_agent import pbx
from connect_asterisk_agent import announcement
from connect_asterisk_agent.dialplan import Snapshot, generate
from connect_asterisk_agent.http_server import managed_action
from connect_asterisk_agent.odoo_client import PersistentClient


def sample(revision=1):
    return dict(protocol=1, revision=revision, destinations=[
        dict(number="101", kind="user", peers=[
            dict(login="desk", transport="udp", password="desk-pass"),
            dict(login="web", transport="webrtc", password="web-pass")]),
        dict(number="700", kind="queue", members=["101"])],
        trunks=[dict(id=3, host="example.org", register=True,
                     login="login", login_from=True, password="provider-pass")],
        routes=[dict(direction="in", trunk=3, match="555", target="700",
                     closed="101", windows=[[1234, 5678]]),
                dict(direction="out", trunk=3, match="99", strip=2)])


def test_managed_files(tmp_path):
    generate(Snapshot(**sample()), tmp_path)
    sip = (tmp_path / 'pjsip.conf').read_text()
    plan = (tmp_path / 'extensions.conf').read_text()
    assert "client_uri=sip:login@example.org:5060" in sip
    assert "from_user=login" in sip and "send_pai=yes" in sip
    assert "webrtc=yes" in sip
    assert "PJSIP/desk&PJSIP/web" in plan
    assert "provider-3" in plan
    assert "exten => 7000,1,Gosub" in plan and "Goto(parkedcalls,7000,1)" in plan
    assert "exten => 7020,1,Gosub" in plan and "Goto(parkedcalls,7020,1)" in plan
    assert "EPOCH" in plan and "5678" in plan
    assert "outbound" not in plan.split("[in-3]")[1]
    assert "desk-pass" not in plan


@pytest.mark.parametrize('bad', ['101\n', 'x@y', '../file', 'user,1', 'provider-1'])
def test_device_boundary(bad):
    spec = sample()
    spec['destinations'][0]['peers'][0]['login'] = bad
    with pytest.raises(ValidationError):
        Snapshot(**spec)


def test_managed_ami_boundary():
    assert managed_action({'Action': 'CoreStatus'})
    assert not managed_action({'Action': 'Command'})
    action = dict(Action='Originate', Priority=1, Context='from-internal',
                  Channel='PJSIP/desk', Exten='101')
    assert managed_action(action)
    assert not managed_action(dict(action, Application='NoOp'))
    assert not managed_action(dict(action, Context='outbound'))
    assert not managed_action(dict(action, Channel='PJSIP/provider-3'))


def test_rejected_reload_rolls_back(tmp_path, monkeypatch):
    monkeypatch.setattr(pbx, 'HOME', tmp_path)
    monkeypatch.setattr(pbx, 'cli', lambda op: '0 active channels' if op == 'calls' else 'Asterisk 24.0')
    (tmp_path / 'initial').mkdir()
    pbx.switch('stable', tmp_path / 'initial')
    pbx.switch('current', tmp_path / 'initial')
    publisher = pbx.Publisher()
    seen = []

    def reload(path):
        seen.append(path)
        if len(seen) == 1:
            raise RuntimeError()

    monkeypatch.setattr(pbx, 'reload_and_verify', reload)
    data = json.dumps(sample())
    digest = hashlib.sha256(data.encode()).hexdigest()
    with pytest.raises(RuntimeError):
        publisher.apply(data, digest)
    assert seen[-1] == (tmp_path / 'current').resolve() == tmp_path / 'initial'
    assert not publisher.blocked
    publisher.apply(data, digest)
    publisher.apply(data, digest)
    assert len(seen) == 3
    assert pbx.Publisher().revision == 1
    assert (tmp_path / 'stable').resolve() == (tmp_path / 'current').resolve()


@pytest.fixture
def managed_home(tmp_path, monkeypatch):
    for key in ('HOME', 'RUN', 'CERT'):
        path = tmp_path / key
        path.mkdir()
        monkeypatch.setattr(pbx, key, path)
    monkeypatch.setattr(pbx, 'MAIL', tmp_path / 'voicemail')
    monkeypatch.setenv('PUBLIC_IP', '192.0.2.9')
    monkeypatch.setenv('LOCAL_NET', '10.80.0.0/16')
    pbx.bootstrap(SimpleNamespace())
    return pbx.HOME


def test_restart_recovers_stable_config_and_rotates_local_ami(managed_home):
    original = (pbx.RUN / 'manager-local.conf').read_text()
    assert 'bindaddr=127.0.0.1' in original
    assert 'tlsenable' not in (pbx.RUN / 'http-local.conf').read_text()
    assert not (pbx.RUN / 'sip-tls.conf').read_text()
    (pbx.CERT / 'fullchain.pem').touch()
    (pbx.CERT / 'privkey.pem').touch()
    pair = pbx.CERT / 'sip'
    pair.mkdir()
    for name in ('fullchain.pem', 'privkey.pem', 'ca.pem'):
        (pair / name).touch()
    staged = managed_home / 'revision-unconfirmed'
    staged.mkdir()
    pbx.switch('current', staged)
    settings = SimpleNamespace()
    pbx.bootstrap(settings)
    assert (managed_home / 'current').resolve() == managed_home / 'initial'
    assert not staged.exists()
    assert settings.ami_password not in original
    assert settings.ami_password in (pbx.RUN / 'manager-local.conf').read_text()
    assert 'tlsenable=yes' in (pbx.RUN / 'http-local.conf').read_text()
    nat = (pbx.RUN / 'nat.conf').read_text()
    assert 'external_media_address=192.0.2.9' in nat and 'local_net=10.80.0.0/16' in nat
    assert (pbx.RUN / 'nat-tcp.conf').read_text() == nat
    tls = (pbx.RUN / 'sip-tls.conf').read_text()
    assert nat in tls and f'ca_list_file={pair}/ca.pem' in tls and 'verify_server=yes' in tls


def test_publish_waits_for_idle_and_checks_live_objects(managed_home, monkeypatch):
    publisher = pbx.Publisher()
    calls = iter((1, 0, 1, 0, 0, 0, 0))
    revisions = []

    def cli(op):
        if op == 'calls':
            return f'{next(calls)} active channels'
        if op == 'revision':
            assert publisher.event_revision() == 0
            checks = json.loads((managed_home / 'current' / 'checks.json').read_text())
            revisions.append(checks['revision'])
            return f'revision-{revisions[-1]})'
        return {
            'version': 'Asterisk 24.0', 'members': 'q700 has 0 calls',
            'codes': 'Pickup *8\nBlind Transfer ##\nAttended Transfer *7',
            'slots': 'Parking Extension : 7000\nParking Spaces : 7001-7020\nParking Time : 60 sec',
            'phones': 'Endpoint: desk/desk\nEndpoint: web\nEndpoint: provider-3',
        }.get(op, '')

    monkeypatch.setattr(pbx, 'cli', cli)
    payload = json.dumps(sample())
    digest = hashlib.sha256(payload.encode()).hexdigest()
    with pytest.raises(ValueError, match='Snapshot mismatch'):
        publisher.apply(payload, '0' * 64)
    for _ in range(2):
        publisher.apply(payload, digest)
        assert publisher.status == 'Waiting for idle PBX'
        assert not list(managed_home.glob('revision-*'))
        assert (managed_home / 'current').resolve() == managed_home / 'initial'
    publisher.apply(payload, digest)
    first = (managed_home / 'stable').resolve()
    assert publisher.event_revision() == 1
    payload = json.dumps(sample(2))
    publisher.apply(payload, hashlib.sha256(payload.encode()).hexdigest())
    assert not first.exists()
    assert revisions == [1, 2]
    assert publisher.event_revision() == pbx.Publisher().event_revision() == 2
    assert (managed_home / 'current').resolve() == (managed_home / 'stable').resolve()


async def test_failed_activation_and_rollback_block_further_updates(managed_home, monkeypatch):
    publisher = pbx.Publisher()
    payload = json.dumps(sample())
    client = MagicMock()
    client.get = AsyncMock(return_value={'snapshot': payload, 'digest': hashlib.sha256(payload.encode()).hexdigest()})
    client.post = AsyncMock(return_value={})
    client.outbox_depth.return_value = 0

    def cli(op):
        if op == 'sip':
            raise RuntimeError('must never be reported')
        return {'calls': '0 active channels', 'version': 'Asterisk 24.0'}.get(op, '')

    monkeypatch.setattr(pbx, 'cli', cli)
    await publisher.sync(client, 1)
    assert publisher.blocked and publisher.event_revision() == 0
    assert (managed_home / 'current').resolve() == managed_home / 'initial'
    assert not list(managed_home.glob('revision-*'))
    assert (managed_home / 'blocked').exists()
    await pbx.Publisher().sync(client, 1)
    client.get.assert_awaited_once_with('/asterisk/api/pbx')
    assert [c.args[1]['status'] for c in client.post.await_args_list] == ['Recovery required'] * 2
    assert 'must never be reported' not in str(client.post.await_args_list)


async def test_older_revision_is_reported_until_the_matching_database_returns(managed_home, monkeypatch):
    monkeypatch.setattr(pbx, 'cli', lambda op: '0 active channels' if op == 'calls' else '')
    publisher = pbx.Publisher()
    publisher.revision = 2
    payload = json.dumps(sample(1))
    client = MagicMock()
    client.get = AsyncMock(return_value={'snapshot': payload, 'digest': hashlib.sha256(payload.encode()).hexdigest()})
    client.post = AsyncMock(return_value={})
    client.outbox_depth.return_value = 0
    for revision in (1, 2):
        await publisher.sync(client, revision)
    assert publisher.event_revision() == 2
    assert [(c.args[1]['revision'], c.args[1]['status']) for c in client.post.await_args_list] == [
        (2, 'Rejected: older than the active revision'), (2, 'Applied')]


async def test_voicemail_retries_only_closed_and_complete_files(managed_home, monkeypatch):
    client = MagicMock()
    client.put_file = AsyncMock(side_effect=[OSError(), None])
    for name, size in [('101-1.1.wav', 100), ('101-2.2.wav', 44),
                       ('invalid.wav', 120), ('101-3.3.wav', 80)]:
        path = pbx.MAIL / name
        path.write_bytes(b'a' * size)
        if name != '101-3.3.wav':
            pbx.os.utime(path, (1, 1))
    monkeypatch.setattr(pbx.asyncio, 'sleep', AsyncMock(side_effect=asyncio.CancelledError))
    for pending in (True, False):
        with pytest.raises(asyncio.CancelledError):
            await pbx.voicemail_worker(client)
        assert (pbx.MAIL / '101-1.1.wav').exists() == pending
        assert not (pbx.MAIL / '101-2.2.wav').exists()
        assert (pbx.MAIL / '101-3.3.wav').exists() and (pbx.MAIL / 'invalid.wav').exists()
    assert [c.args for c in client.put_file.await_args_list] == [
        ('/asterisk/webhook/voicemail/101-1.1.wav', b'a' * 100)] * 2


async def test_events_survive_restart(tmp_path):
    args = dict(base_url='http://invalid', token='test', spool=tmp_path / 'events.sqlite',
                batch_window=0.01)
    client = PersistentClient(**args)
    client.enqueue_event({'Event': 'Newchannel'})
    client.enqueue_event({'Event': 'Hangup'})
    await client.close()
    client = PersistentClient(**args)
    assert client.outbox_depth() == 2
    client.post = AsyncMock(return_value={'ok': True})
    task = asyncio.create_task(client.outbox_worker())
    try:
        for _ in range(20):
            await asyncio.sleep(.01)
            if not client.outbox_depth():
                break
        assert client.outbox_depth() == 0
        client.post.assert_awaited_once_with('/asterisk/webhook/events',
                                             [{'Event': 'Newchannel'}, {'Event': 'Hangup'}])
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await client.close()


def test_queue_position_and_priority(tmp_path):
    spec = sample()
    spec['destinations'][1]['announce'] = 35
    spec['routes'][1].update(backup=4)
    spec['trunks'].append(dict(id=4, host="backup.example.org"))
    generate(Snapshot(**spec), tmp_path)
    assert 'announce-frequency=35' in (tmp_path / 'queues.conf').read_text()
    plan = (tmp_path / 'extensions.conf').read_text()
    backup = next(line for line in plan.splitlines() if '@provider-4' in line)
    assert 'CONGESTION' in backup and 'CHANUNAVAIL' in backup
    assert 'BUSY' not in backup


def test_offline_recording_and_retention(tmp_path):
    import os
    from connect_asterisk_agent.recordings import RecordingUploader

    args = dict(odoo=AsyncMock(), state_path=str(tmp_path / 'state.json'),
                enabled=False, managed=True, retention_days=2)
    uploader = RecordingUploader(**args)
    files = [tmp_path / (name + '.wav') for name in ('pending', 'uploaded', 'new', 'local')]
    for path in files:
        path.write_bytes(b'wave')
    uploader.schedule('pending', str(files[0]))
    restored = RecordingUploader(**args)
    assert restored.pending_count() == 1
    for audio in files[:3]:
        restored._mark_uploaded(audio)
        os.utime(audio.with_suffix('.wav.uploaded'), (10, 10))
    files[2].write_bytes(b'changed')
    restored.expire_uploaded(tmp_path)
    assert [p.exists() for p in files] == [True, False, True, True]


def sample_with_prompt():
    import base64
    import io
    import wave

    buf = io.BytesIO()
    with wave.open(buf, 'wb') as stream:
        stream.setparams((1, 2, 8000, 0, 'NONE', ''))
        stream.writeframes(bytes(1600))
    spec = sample()
    spec['media'] = {'1': base64.b64encode(buf.getvalue()).decode()}
    return spec


def notice_plan():
    spec = sample_with_prompt()
    spec['routes'][1].update(match='+1555', caller='+15551112222', length=11, strip=1,
                             announcement={'route': 32, 'sound': 1})
    return spec


def notice_command():
    return dict(nonce='f' * 32, revision=1, ref='a' * 32, route=32, number='+15551234567',
                expires=int(time.time()) + 20)


def test_announcement_context_and_exact_route(tmp_path):
    spec = Snapshot(**notice_plan())
    generate(spec, tmp_path)
    plan = (tmp_path / 'extensions.conf').read_text()
    assert '[pbx-announcement]' in plan and 'PBX_ANNOUNCEMENT=refused' in plan
    assert 'include => pbx-announcement' not in plan
    policy = announcement.permissions(spec)
    assert 'password' not in json.dumps(policy)
    command = notice_command()
    request = announcement.originate(policy, command, command['nonce'])
    assert request['Channel'] == 'PJSIP/15551234567@provider-3'
    assert request['Context'] == 'pbx-announcement' and request['Exten'] == '32'
    assert request['CallerID'] == '+15551112222'
    assert not managed_action(request)
    assert not managed_action(dict(Action='Originate', Priority=1, Context='from-internal',
                                   Channel='PJSIP/desk', Exten='101', ChannelId=request['ChannelId']))
    for bad in [dict(route=12), dict(nonce='c' * 32), dict(number='+14441234567'), dict(expires=100),
                dict(revision=True), dict(number='+15551234567\n'), dict(ref='x'), dict(override='ignored')]:
        assert not announcement.originate(policy, dict(command, **bad), command['nonce'])
    policy['routes'].insert(0, dict(key=None, prefix='+1', length=0))
    assert not announcement.originate(policy, command, command['nonce'])


@pytest.mark.parametrize('bad', [
    dict(direction='in'), dict(caller=None), dict(backup=3), dict(strip=2), dict(prepend='9'),
    dict(length=0), dict(match=''), dict(announcement=dict(route=32, sound=8)),
])
def test_reject_unsafe_notice_routes(bad):
    spec = notice_plan()
    spec['routes'][1].update(bad)
    with pytest.raises(ValidationError):
        Snapshot(**spec)


async def test_delivery_is_reserved_before_originate_even_on_timeout_and_restart(tmp_path):
    args = dict(base_url='http://invalid', token='test', spool=tmp_path / 'notices.sqlite')
    client = PersistentClient(**args)
    ami = AsyncMock()
    ami.action.side_effect = [[], TimeoutError()]
    policy = announcement.permissions(Snapshot(**notice_plan()))
    job = notice_command()
    await announcement.deliver(ami, client, policy, job, job['nonce'])
    assert ami.action.await_count == 2
    assert json.loads(client.db.execute('SELECT payload FROM events').fetchone()[0])['State'] == 'unknown'
    await client.close()
    client = PersistentClient(**args)
    client.db.execute('DELETE FROM events')
    await announcement.deliver(ami, client, policy, job, job['nonce'])
    assert ami.action.await_count == 2
    ami.action.side_effect = [[{'Channel': 'busy'}]]
    await announcement.deliver(ami, client, policy, dict(job, ref='d' * 32), job['nonce'])
    assert ami.action.await_count == 3 and client.outbox_depth() == 1
    await client.close()


async def test_announcement_minimum_gap_measured_after_ami(monkeypatch, tmp_path):
    clock = 50.0
    monkeypatch.setattr(pbx, 'time', SimpleNamespace(monotonic=lambda: clock))
    monkeypatch.setattr(pbx, 'HOME', tmp_path)
    monkeypatch.setattr(pbx, 'MAIL', tmp_path)
    monkeypatch.setattr(pbx, 'cli', lambda op: '0 active channels' if op == 'calls' else '')
    agent = pbx.Publisher()
    agent.revision = 1
    agent.announcements = announcement.permissions(Snapshot(**notice_plan()))
    ami = AsyncMock()
    ami.action.return_value = []
    client = MagicMock()
    client.outbox_depth.return_value = 0
    client.post = AsyncMock(return_value={'announcement': notice_command()})

    async def delayed_reply(*args):
        nonlocal clock
        clock += 5

    deliver = AsyncMock(side_effect=delayed_reply)
    monkeypatch.setattr(announcement, 'deliver', deliver)
    await agent.sync(client, 1, ami)
    assert deliver.await_count == 1
    clock = 84.99
    await agent.sync(client, 1, ami)
    assert client.post.call_args.args[1]['announcement_nonce'] is None
    assert deliver.await_count == 1
    clock = 85.0
    await agent.sync(client, 1, ami)
    assert deliver.await_count == 2
    clock = 140.0
    agent.stopping = True
    await agent.sync(client, 1, ami)
    assert client.post.call_args.args[1]['announcement_nonce'] is None
    assert deliver.await_count == 2


@pytest.mark.parametrize('shutdown', [True, False])
async def test_supervisor_distinguishes_group_shutdown_from_server_loss(monkeypatch, shutdown):
    from connect_asterisk_agent import __main__ as agent
    stop = asyncio.Event()
    running = asyncio.Event()
    closed = asyncio.Event()

    async def run(_settings, shared):
        assert shared is stop
        running.set()
        await shared.wait()
        closed.set()

    async def exit_server():
        await asyncio.wait_for(running.wait(), 2)
        if shutdown:
            stop.set()
        return 0

    server = MagicMock(returncode=0)
    server.wait = exit_server
    monkeypatch.setattr(pbx, 'bootstrap', lambda settings: None)
    monkeypatch.setattr(pbx, 'cli', lambda name: 'fully booted')
    monkeypatch.setattr(pbx.asyncio, 'create_subprocess_exec', AsyncMock(return_value=server))
    monkeypatch.setattr(agent, 'shutdown_event', lambda: stop)
    monkeypatch.setattr(agent, 'run', run)
    if shutdown:
        await asyncio.wait_for(pbx.supervise(None), 3)
    else:
        with pytest.raises(RuntimeError, match='Asterisk stopped unexpectedly'):
            await asyncio.wait_for(pbx.supervise(None), 3)
    assert closed.is_set()


def test_announcement_events_are_minimal():
    uid = 'pbx-notice-' + 'e' * 32
    assert announcement.delivery_event(dict(Event='Newchannel', Uniqueid='normal')) is None
    assert announcement.delivery_event(dict(Event='Newchannel', Uniqueid=uid)) == {}
    rejected = announcement.delivery_event(dict(Event='VarSet', Variable='PBX_ANNOUNCEMENT', Uniqueid=uid,
                                                 CallerIDNum='+15551234567', Value='refused'))
    assert rejected['State'] == 'refused' and rejected['Ref'] == 'e' * 32
    assert set(rejected) == {'Event', 'EventTime', 'State', 'Ref'}
    assert announcement.delivery_event(dict(Event='Hangup', Cause='16', Uniqueid=uid))['State'] == 'ended'


def test_call_application(tmp_path):
    spec = sample_with_prompt()
    spec['destinations'].append(dict(number='650', kind='application', steps=[
        dict(op='prefix', value='+1', target='101'), dict(op='play', sound=1),
        dict(op='say', value='001'), dict(op='wait', seconds=1),
        dict(op='music', seconds=2, sound=1), dict(op='goto', target='700')]))
    generate(Snapshot(**spec), tmp_path)
    plan = (tmp_path / 'extensions.conf').read_text()
    body = plan.split('exten => 650,1,Set(PBX_DEST=application-650)')[1].split('same => n(done),Hangup()')[0]
    parts = ['FILTER(0-9+', '?pbx,101,1)', 'Answer()', 'Playback(', 'PLAYBACKSTATUS', 'SayDigits(001)',
             'Wait(1)', 'MusicOnHold(app-1,2)', 'Goto(pbx,700,1)']
    assert sorted(parts, key=body.index) == parts
    assert body.count('Answer()') == 1
    assert '[app-1]' in (tmp_path / 'musiconhold.conf').read_text()


@pytest.mark.parametrize('steps', [
    [], [dict(op='wait', seconds=1)], [dict(op='hangup'), dict(op='hangup')],
    [dict(op='goto', target='650')], [dict(op='goto', target='999')],
    [dict(op='prefix', value='+1', target='650'), dict(op='hangup')],
    [dict(op='prefix', value='12,34', target='101'), dict(op='hangup')],
    [dict(op='play', sound=999), dict(op='hangup')],
    [dict(op='music', seconds=0, sound=1), dict(op='hangup')],
    [dict(op='say', value='1\n2'), dict(op='hangup')],
    [dict(op='wait', seconds=60)] * 3 + [dict(op='hangup')],
    [dict(op='wait', seconds=1)] * 24 + [dict(op='hangup')],
    [dict(op='other')], [dict(op='hangup', command='other')],
])
def test_invalid_application_steps(steps):
    spec = sample_with_prompt()
    spec['destinations'].append(dict(number='650', kind='application', steps=steps))
    with pytest.raises(ValidationError):
        Snapshot(**spec)


def test_ivr_and_cascade(tmp_path):
    spec = sample_with_prompt()
    menu = dict(number='600', kind='ivr', sound=1, attempts=4, choices={'01': '101', '1': '700'})
    spec['destinations'].append(menu)
    spec['routes'] = [
        dict(direction='in', trunk=3, match='001', target='101', timeout=6, greeting=1, cascade=True),
        dict(direction='in', trunk=3, match='001', target='700', timeout=8, cascade=True),
        dict(direction='in', trunk=3, match='001', target='600')]
    generate(Snapshot(**spec), tmp_path)
    plan = (tmp_path / 'extensions.conf').read_text()
    assert 'ReadExten(PBX_INPUT,' in plan and 'menu-600,p,25' in plan
    assert '[menu-600]\nexten => 01,1,NoOp()\nexten => 1,1,NoOp()' in plan
    assert '?pbx,101,1)' in plan and '?pbx,${PBX_INPUT}' not in plan
    assert '${TRIES}<4' in plan
    incoming = plan.split('[in-3]')[1]
    assert incoming.index('Playback(') < incoming.index('Dial(PJSIP/desk&PJSIP/web,6,')
    assert 'NOANSWER' in incoming and 'TIMEOUT' in incoming and ',,,8)' in incoming
    assert 'outbound' not in incoming and 'Goto(pbx,600,1)' in incoming
    for changes in (dict(attempts=0), dict(choices={'1#': '101'}), dict(choices={'1': '99999'})):
        with pytest.raises(ValidationError):
            Snapshot(**dict(spec, destinations=spec['destinations'][:-1] + [dict(menu, **changes)]))
    with pytest.raises(ValidationError, match='Missing next'):
        Snapshot(**dict(spec, routes=spec['routes'][:1]))


def test_mobile_targets_are_bound_to_the_approved_rule(tmp_path):
    spec = sample()
    rule = spec['routes'][1]
    rule.update(match='+1202', strip=2, prepend='9', length=11, caller='+12025550199')
    mobile = dict(number='+12025550123', route=1, timeout=14)
    spec['destinations'][0]['mobile'] = mobile
    generate(Snapshot(**spec), tmp_path)
    plan = (tmp_path / 'extensions.conf').read_text()
    assert 'Set(CALLERID(num)=+12025550199)' in plan
    assert 'Dial(PJSIP/92025550123@provider-3,14,ib(pbx-trace^s^1))' in plan
    assert 'Set(PBX_DEST=mobile-101)' in plan
    for changes in (dict(number='12025550123'), dict(number='+44205550123'),
                    dict(route=0), dict(route=-1), dict(route=8), dict(timeout=0)):
        spec['destinations'][0]['mobile'] = dict(mobile, **changes)
        with pytest.raises(ValidationError):
            Snapshot(**spec)
    spec['destinations'][0]['mobile'] = mobile
    for changes in (dict(caller=None), dict(length=10), dict(strip=12)):
        with pytest.raises(ValidationError):
            Snapshot(**dict(spec, routes=[spec['routes'][0], dict(rule, **changes)]))


def test_features_are_activated_together(tmp_path):
    spec = sample()
    spec['features'] = dict(pickup='*85', blind='#6', attended='*75', abort='*06',
                            park=8100, slots=4, seconds=25)
    spec['destinations'][0]['pickup_group'] = 12
    snapshot = Snapshot(**spec)
    generate(snapshot, tmp_path)
    assert 'pickup_group=12' in (tmp_path / 'pjsip.conf').read_text()
    assert 'pickupexten=*85' in (tmp_path / 'features.conf').read_text()
    assert 'parkpos => 8101-8104' in (tmp_path / 'res_parking.conf').read_text()
    plan = (tmp_path / 'extensions.conf').read_text()
    assert 'exten => *85,1,' in plan and 'Goto(parkedcalls,8104,1)' in plan
    assert 'Goto(parkedcalls,7000,1)' not in plan
    parking = 'Parking Extension   :  8100\nParking Spaces      :  8101-8104\nParking Time        :  25 sec\n'
    codes = 'Pickup     *8 *85  \nBlind Transfer  #   #6  \nAttended Transfer     *75   '
    assert snapshot.features.matches(codes, parking)
    assert not snapshot.features.matches(codes, parking.replace('25 sec', '60 sec'))
    assert not snapshot.features.matches(codes.replace('*75', '*7'), parking)
    Snapshot(**sample()).features.write(tmp_path, missing_only=True)
    assert 'pickupexten=*85' in (tmp_path / 'features.conf').read_text()
    for change in (dict(pickup='*43'), dict(pickup='*7'), dict(park=690, slots=10),
                   dict(slots=110), dict(abort=';code'), dict(blind='#')):
        with pytest.raises(ValidationError):
            Snapshot(**dict(spec, features=change))


async def test_empty_recordings_expire_with_retention(tmp_path, monkeypatch):
    import os
    from connect_asterisk_agent import recordings

    monkeypatch.setattr(recordings, 'STABLE_POLL_DELAY', 0)
    client = AsyncMock()
    uploader = recordings.RecordingUploader(client, str(tmp_path / 'state.json'), managed=True, retention_days=2)
    path = tmp_path / '1.1.wav'
    path.write_bytes(bytes(44))
    assert not await uploader._upload('1.1', str(path))
    client.put_file.assert_not_called()
    os.utime(tmp_path / '1.1.wav.uploaded', (10, 10))
    uploader.expire_uploaded(tmp_path)
    assert not list(tmp_path.glob('*.wav*'))


def test_managed_entry_point_accepts_an_unknown_log_level(monkeypatch):
    import runpy
    from connect_asterisk_agent import __main__ as agent

    for key, value in dict(ODOO_URL='https://odoo.invalid', AGENT_TOKEN='x' * 32,
                           MANAGED_PBX='true', LOG_LEVEL='verbose').items():
        monkeypatch.setenv(key, value)
    levels = []
    monkeypatch.setattr(agent, 'setup_logging', levels.append)
    monkeypatch.setattr('asyncio.run', lambda coro: coro.close())
    monkeypatch.setattr('os.umask', lambda mask: 0)
    runpy.run_module('connect_asterisk_agent.pbx', run_name='__main__')
    assert levels == ['verbose']
