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
