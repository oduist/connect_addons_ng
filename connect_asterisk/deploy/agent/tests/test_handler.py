"""AMI handler pipeline tests (filter → trim → stamp → enqueue)."""
from unittest.mock import MagicMock

from connect_asterisk_agent.ami_handler import AMIHandler
from connect_asterisk_agent.ami import AMIClient
from connect_asterisk_agent.call_state import CallState


async def test_event_uses_revision_at_intake_even_when_the_ami_consumer_is_delayed():
    ami = AMIClient('localhost', 5038, 'test', 'test')
    handler = AMIHandler(odoo=MagicMock(), call_state=CallState(), recordings=None, managed=True)
    revision = 41
    ami.pbx_revision = lambda: revision
    for revision in (41, 0, 42):
        ami._dispatch(dict(Event='Newchannel', Uniqueid=str(revision), Channel='PJSIP/desk-01'))
    revision = 43
    events = ami.events()
    for expected in (41, 0, 42):
        handler.handle(await anext(events))
        assert handler.odoo.enqueue_event.call_args.args[0]['PBXRevision'] == expected


def _handler(recordings=None):
    odoo = MagicMock()
    state = CallState()
    handler = AMIHandler(
        odoo=odoo, call_state=state, recordings=recordings)
    return handler, odoo, state


def test_forwarded_event_trimmed_and_stamped():
    handler, odoo, _ = _handler()
    handler.handle({
        "Event": "Newchannel",
        "Uniqueid": "uid-1",
        "Linkedid": "uid-1",
        "Channel": "PJSIP/101-0001",
        "CallerIDNum": "101",
        "Exten": "102",
        "ChannelStateDesc": "Ring",
        "AccountCode": "noise",
        "Language": "en",
    })
    assert odoo.enqueue_event.call_count == 1
    payload = odoo.enqueue_event.call_args.args[0]
    assert payload["Event"] == "Newchannel"
    assert payload["Uniqueid"] == "uid-1"
    assert isinstance(payload["EventTime"], float)
    assert "AccountCode" not in payload
    assert "Language" not in payload


def test_disallowed_event_dropped():
    handler, odoo, _ = _handler()
    handler.handle({"Event": "PeerStatus", "Channel": "PJSIP/101"})
    handler.handle({"Event": "Newchannel", "Channel": "Local/1@x-0001;1"})
    assert odoo.enqueue_event.call_count == 0
    assert handler.dropped_count == 2


def test_managed_local_pair_keeps_recording_owner_across_restart(tmp_path):
    path = tmp_path / "channels.json"
    odoo, uploader = MagicMock(), MagicMock()
    handler = AMIHandler(odoo, CallState(path=path), uploader, managed=True)
    control = dict(Channel="Local/+15550101001@from-internal-00000001;1",
                   Uniqueid="control", Linkedid="control")
    dial = dict(control, Channel=control["Channel"][:-1] + "2", Uniqueid="dial")
    handler.handle(dict(control, Event="Newchannel"))
    handler.handle(dict(dial, Event="Newchannel", Exten="+15550101001"))
    handler.handle(dict(dial, Event="VarSet", Variable="MIXMONITOR_FILENAME",
                        Value="/var/spool/asterisk/monitor/dial.wav"))
    handler = AMIHandler(odoo, CallState(path=path), uploader, managed=True)
    handler.handle(dict(dial, Event="NewCallerid", CallerIDNum="+15550101002"))
    peer = dict(Channel="PJSIP/provider-3-0001", Uniqueid="sip", Linkedid="control")
    handler.handle(dict(peer, Event="Newchannel"))
    handler.handle(dict(peer, Event="NewCallerid", CallerIDNum="+15550101001"))
    handler.handle(dict(dial, Event="Newstate", ChannelStateDesc="Up"))
    handler.handle(dict(control, Event="Hangup"))
    handler.handle(dict(dial, Event="Hangup"))
    handler = AMIHandler(odoo, CallState(path=path), uploader, managed=True)
    handler.handle(dict(peer, Event="Hangup"))
    handler.handle(dict(dial, Event="Hangup"))
    events = [c.args[0] for c in odoo.enqueue_event.call_args_list]
    assert [e["Uniqueid"] for e in events] == ["dial", "dial", "dial", "sip", "dial", "dial", "sip"]
    assert all(e["Linkedid"] == "dial" for e in events)
    assert events[2]["CallerIDNum"] == "+15550101002"
    uploader.schedule.assert_called_once_with("dial", "/var/spool/asterisk/monitor/dial.wav")
    assert not handler.call_state.active_uniqueids()
    assert not handler.call_state._local_roots


def test_nested_local_helpers_do_not_replace_the_root():
    odoo = MagicMock()
    handler = AMIHandler(odoo, CallState(), None, managed=True)
    handler.handle(dict(Event="Newchannel", Channel="PJSIP/101-1", Uniqueid="a", Linkedid="a"))
    for half in ("1", "2"):
        e = dict(Channel="Local/101@from-queue-0001;" + half, Uniqueid="b" + half, Linkedid="a")
        handler.handle(dict(e, Event="Newchannel"))
        handler.handle(dict(e, Event="Hangup"))
    handler.handle(dict(Event="Newchannel", Channel="PJSIP/102-2", Uniqueid="c", Linkedid="a"))
    assert odoo.enqueue_event.call_count == 2
    assert odoo.enqueue_event.call_args.args[0]["Linkedid"] == "a"
    assert handler.call_state.active_uniqueids() == {"a", "c"}


def test_hangup_schedules_recording_upload():
    recordings = MagicMock()
    handler, _, state = _handler(recordings=recordings)
    handler.handle({
        "Event": "Newchannel", "Uniqueid": "uid-1", "Linkedid": "uid-1",
        "Channel": "PJSIP/101-0001", "ChannelStateDesc": "Ring"})
    handler.handle({
        "Event": "VarSet", "Uniqueid": "uid-1",
        "Channel": "PJSIP/101-0001",
        "Variable": "MIXMONITOR_FILENAME", "Value": "/tmp/uid-1.wav"})
    handler.handle({
        "Event": "Hangup", "Uniqueid": "uid-1", "Linkedid": "uid-1",
        "Channel": "PJSIP/101-0001", "Cause": "16",
        "ChannelStateDesc": "Up"})
    recordings.schedule.assert_called_once_with("uid-1", "/tmp/uid-1.wav")


def test_set_events_narrows_allowlist():
    handler, odoo, _ = _handler()
    handler.set_events(["Hangup"])
    handler.handle({
        "Event": "Newchannel", "Uniqueid": "u", "Channel": "PJSIP/1-1",
        "ChannelStateDesc": "Ring"})
    assert odoo.enqueue_event.call_count == 0
    handler.handle({
        "Event": "Hangup", "Uniqueid": "u", "Channel": "PJSIP/1-1",
        "Cause": "16"})
    assert odoo.enqueue_event.call_count == 1
