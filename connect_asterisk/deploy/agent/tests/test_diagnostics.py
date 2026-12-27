import json
from unittest.mock import MagicMock

from connect_asterisk_agent.ami_handler import AMIHandler
from connect_asterisk_agent.diagnostics import peers, DiskUsage

CONTACTS = """
  Contact:  <Aor/ContactUri..............................> <Hash....> <Status> <RTT(ms)..>
  Contact:  provider-3/sip:example.org:5060                a4e8719e5d Avail       240.210
  Contact:  201/sip:201@192.0.2.3:5060;ob                 56934939be Avail         0.310
Objects found: 2
"""
REGISTRATIONS = """
 provider-3/sip:example.org:5060     provider-3       Registered        (exp. 3284s)
Objects found: 1
"""


def test_pjsip_samples_from_active_revision(tmp_path):
    (tmp_path / 'checks.json').write_text(json.dumps({'peers': ['201', '202', 'provider-3']}))
    (tmp_path / 'pjsip.conf').write_text('[provider-3]\ntype=registration\n')
    assert peers(tmp_path, CONTACTS, REGISTRATIONS) == [
        dict(peer='201', state='registered', latency_ms=0.31),
        dict(peer='202', state='offline', latency_ms=None),
        dict(peer='provider-3', state='registered', latency_ms=240.21),
    ]
    failed = peers(tmp_path, CONTACTS, REGISTRATIONS.replace('Registered', 'Rejected'))
    assert failed[-1]['state'] == 'rejected'
    assert peers(tmp_path, 'No objects found.', 'No objects found.')[-1]['state'] == 'unregistered'
    assert peers(tmp_path, CONTACTS.replace('Avail', 'Unavail'), REGISTRATIONS)[0]['state'] == 'unreachable'
    for text in ('', 'Error', CONTACTS.replace('found: 2', 'found: 3')):
        assert peers(tmp_path, text, REGISTRATIONS) is None
    (tmp_path / 'checks.json').write_text(json.dumps({'peers': ['provider-3'], 'registrations': []}))
    assert peers(tmp_path, CONTACTS, 'No objects found.')[0]['state'] == 'reachable'


def test_contact_events_are_minimal_and_managed_only():
    event = {'Event': 'ContactStatus', 'AOR': '201', 'ContactStatus': 'Removed',
             'URI': 'sip:201@example.org', 'UserAgent': 'phone'}
    client = MagicMock()
    AMIHandler(client, MagicMock(), None).handle(event)
    handler = AMIHandler(client, MagicMock(), None, managed=True)
    handler.handle(dict(event, AOR='provider-1'))
    handler.handle(dict(event, AOR='unsafe/login'))
    client.enqueue_event.assert_not_called()
    handler.handle(event)
    value = client.enqueue_event.call_args.args[0]
    assert set(value) == {'Event', 'AOR', 'ContactStatus', 'EventTime'}
    assert value['ContactStatus'] == 'Removed'


def test_disk_accounting_skips_symlinks_and_bounds_scan(tmp_path):
    home = tmp_path / 'state'
    home.mkdir()
    (home / 'events.sqlite-wal').write_bytes(b'1234')
    (home / 'rev').mkdir()
    (home / 'rev' / 'pjsip.conf').write_bytes(b'aa')
    (home / 'current').symlink_to(home / 'rev')
    (home / 'link').symlink_to(tmp_path)
    for folder in ('monitor', 'voicemail', 'logs'):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / 'media').write_text('123')
    usage = DiskUsage(home, tmp_path, tmp_path / 'logs')
    assert usage.sample() == dict(config=2, events=4, recordings=3, voicemail=3, logs=3, partial=False)
    assert not usage.sample(limit=1)['partial']
    assert DiskUsage(home, tmp_path).sample(limit=1)['partial']


def test_private_call_log_reduction(tmp_path):
    from connect_asterisk_agent.trace import CallLogs
    path = tmp_path / 'oduist'
    logs = CallLogs(path)
    logs.link({'Value': '[C-00000001]', 'Uniqueid': '123.0'})
    path.write_text('[Dec 22 19:01:02] NOTICE[166][C-00000001] app_dial.c: Unable to create channel SECRET\n'
                    '[Dec 22 19:01:02] ERROR[166][C-00000002] app_dial.c: other call\n')
    rows = logs.read()
    assert len(rows) == 1 and rows[0]['Source'] == 'app_dial.c'
    assert rows[0]['Category'] == 'Channel unavailable'
    assert 'SECRET' not in str(rows)
    assert logs.read() == []


def test_call_application_trace_contains_only_the_step_type():
    from connect_asterisk_agent.trace import technical_event
    for action in ['SayDigits', 'Wait', 'MusicOnHold', 'ReadExten']:
        data = technical_event(dict(Event='Newexten', Application=action, Context='pbx',
                                    AppData='SECRET', Priority='3', Extension='SECRET'))
        assert data.pop('EventTime') > 0
        assert data == dict(Event='Newexten', Application=action, Context='pbx', Priority='3')


def test_trace_never_forwards_freeform_data():
    from connect_asterisk_agent.call_state import CallState
    client = MagicMock()
    handler = AMIHandler(client, CallState(), None, managed=True)
    channel = dict(Uniqueid='abc', Linkedid='abc', Channel='PJSIP/101-00000001')
    handler.handle(dict(channel, Event='Newexten', Application='Dial', Context='pbx',
                        AppData='SECRET', Priority='3', Extension='SECRET'))
    for key, text in [('PBX_SIPID', 'SECRET'), ('PBX_LOGID', '[C-0000000a]'),
                      ('RTPAUDIOQOS', 'lp=0;rxjitter=0.25;SECRET=anything;rxcount=9;rtt=nan'),
                      ('OTHER_VAR', 'SECRET')]:
        handler.handle(dict(channel, Event='VarSet', Variable=key, Value=text))
    data = [c.args[0] for c in client.enqueue_event.call_args_list]
    assert len(data) == 4 and 'SECRET' not in str(data)
    assert data[0]['Application'] == 'Dial'
    assert len(data[1]['Value']) == 32
    assert data[-1]['Value'] == 'lp=0;rxjitter=0.25;rxcount=9'


def test_provider_boot_grace_is_bounded_and_ends_on_success(monkeypatch, tmp_path):
    from connect_asterisk_agent import pbx
    monkeypatch.setattr(pbx, 'HOME', tmp_path)
    state = pbx.Publisher()
    monkeypatch.setattr(pbx, 'peers', lambda *args: [{'state': 'unregistered'}])
    assert state.observe_peers('', '') is None
    state.warming_until = 0
    assert state.observe_peers('', '') == [{'state': 'unregistered'}]
    state = pbx.Publisher()
    monkeypatch.setattr(pbx, 'peers', lambda *args: [{'state': 'registered'}])
    assert state.observe_peers('', '') == [{'state': 'registered'}]
    assert state.warming_until == 0


def test_call_log_burst_resumes_after_a_full_batch(tmp_path):
    from connect_asterisk_agent.trace import CallLogs
    path = tmp_path / 'oduist'
    logs = CallLogs(path)
    logs.link({'Value': '[C-00000001]', 'Uniqueid': '123.0'})
    path.write_text(''.join(f'[Dec 22 19:01:02] NOTICE[1][C-00000001] app_dial.c:{n} test: x\n'
                            for n in range(150)) + '[Dec 22 19:01:03] NOTICE[1][C-0000')
    assert [row['Line'] for row in logs.read()] == [str(n) for n in range(100)]
    assert [row['Line'] for row in logs.read()] == [str(n) for n in range(100, 150)]
    with path.open('a') as stream:
        stream.write('0001] app_dial.c:150 test: x\n')
    assert [row['Line'] for row in logs.read()] == ['150']


def test_large_call_log_is_read_before_truncation(tmp_path):
    from connect_asterisk_agent.trace import CallLogs
    path = tmp_path / 'oduist'
    logs = CallLogs(path)
    logs.link({'Value': '[C-00000001]', 'Uniqueid': '123.0'})
    path.write_text(('x' * 127 + '\n') * 8192 + ''.join(
        f'[Dec 22 19:01:02] NOTICE[1][C-00000001] app_dial.c:{n} test: x\n' for n in range(150)))
    assert len(logs.read()) == 100
    assert [row['Line'] for row in logs.read()] == [str(n) for n in range(100, 150)]
    assert path.stat().st_size == 0
    path.write_bytes(b'x' * (4 * 1024 * 1024))
    assert logs.read() == [] and path.stat().st_size == 0


def test_queue_rounds_are_traced():
    from connect_asterisk_agent.trace import technical_event
    event = dict(Event='Newexten', Uniqueid='1.1', Application='Queue', Context='rounds-700', Priority='5')
    assert technical_event(event)['Context'] == 'rounds-700'
