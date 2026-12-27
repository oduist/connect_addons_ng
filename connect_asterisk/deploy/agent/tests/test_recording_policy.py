import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from connect_asterisk_agent.__main__ import ami_loop
from connect_asterisk_agent.ami import AMIClient
from connect_asterisk_agent.ami_handler import AMIHandler
from connect_asterisk_agent.call_state import CallState
from connect_asterisk_agent.dialplan import generate, Snapshot


@pytest.mark.parametrize("lost", ["scope", "BridgeEnter", "BridgeLeave", "MixMonitorStop"])
async def test_fifo_overflow_blocks_only_audio_with_missing_boundaries(tmp_path, lost):
    state = CallState(path=tmp_path / 'channels.json')
    ami = AMIClient('localhost', 5038, 'test', 'test')
    ami._events = asyncio.Queue(maxsize=2)
    ami.on_drop = state.lost_event
    channel = dict(Uniqueid='1700.1', Linkedid='1700.1', Channel='PJSIP/desk-0001')
    flag = dict(channel, Event='VarSet', Variable='PBX_SCOPED_RECORD', Value='1')
    if lost == 'scope':
        ami._dispatch(flag)
    else:
        state.scoped_recording(flag)
        ami._dispatch(dict(channel, Event=lost))
    for _ in range(5):
        ami._dispatch(dict(channel, Event='Newexten'))
    assert ami._events.qsize() == 2
    state = CallState(path=state.path)
    state.on_event(dict(channel, Event='VarSet', Variable='MIXMONITOR_FILENAME', Value='1700.1.wav'))
    state.scoped_recording(dict(channel, Event='BridgeEnter'))
    state.scoped_recording(dict(channel, Event='BridgeLeave'))
    state.acknowledge_stop('1700.1')
    state.scoped_recording(dict(channel, Event='MixMonitorStop'))
    state.on_event(dict(channel, Event='Hangup'))
    assert not state.pop_recording('1700.1')
    state.on_event(dict(Event='VarSet', Uniqueid='1700.2', Variable='MIXMONITOR_FILENAME', Value='1700.2.wav'))
    assert state.pop_recording('1700.2') == '1700.2.wav'


def test_selective_bridged_policy(tmp_path):
    phone = dict(number='201', kind='user', recording='never',
                 peers=[dict(login='desk', transport='udp', password='pass')])
    queue = dict(number='700', kind='queue', members=['201'])
    spec = dict(protocol=1, revision=5, record=True, record_default=False,
                destinations=[phone, queue], trunks=[dict(id=1, host='example.org'),
                dict(id=2, ingress=1, host='sip.example.org', recording='always')],
                routes=[dict(direction='in', trunk=2, target='700'),
                        dict(direction='out', trunk=1, backup=2)])
    generate(Snapshot(**spec), tmp_path)
    sip = (tmp_path / 'pjsip.conf').read_text()
    plan = (tmp_path / 'extensions.conf').read_text()
    assert 'set_var=PBX_DEVICE_RECORD=never' in sip and 'set_var=PBX_DEVICE_RECORD=always' in sip
    assert 'Set(__PBX_FROM_RECORD=always)' in plan.split('[in-1]')[1]
    assert plan.count('U(pbx-record)') == 3 and ',,pbx-record)' in plan
    assert plan.count('MixMonitor(') == 1
    decision = plan.split('[pbx-record]')[1]
    assert decision.index('never') < decision.index('always') < decision.index('MixMonitor(')
    generate(Snapshot(**dict(spec, record=False)), tmp_path)
    assert 'MixMonitor(' not in (tmp_path / 'extensions.conf').read_text()
    phone['recording'] = 'bad'
    with pytest.raises(ValidationError):
        Snapshot(**spec)


def test_transferred_caller_keeps_recording_and_provider_policy(tmp_path):
    phone = dict(number='201', kind='user', peers=[dict(login='desk', transport='udp', password='pass')])
    spec = dict(protocol=1, revision=5, record=True, destinations=[phone],
                trunks=[dict(id=1, host='example.org'), dict(id=2, ingress=1, host='sip.example.org')],
                routes=[dict(direction='in', trunk=2, target='201')])
    generate(Snapshot(**spec), tmp_path)
    plan = (tmp_path / 'extensions.conf').read_text()
    guard = ('ExecIf($["${MIXMONITOR_FILENAME}"=""]?'
             'MixMonitor(/var/spool/asterisk/monitor/${UNIQUEID}.wav,b))')
    assert plan.count(guard) == plan.count('MixMonitor(') == 3
    spec['trunks'][1]['recording'] = 'never'
    generate(Snapshot(**spec), tmp_path)
    plan = (tmp_path / 'extensions.conf').read_text()
    assert 'Set(PBX_DEVICE_RECORD=never)' in plan.split('[in-1]')[1]
    assert 'Set(__PBX_FROM_RECORD=${PBX_DEVICE_RECORD})' in plan.split('[from-internal]')[1].split('[pbx]')[0]


async def test_scoped_recording_stops_at_bridge_leave():
    async def events():
        for i in [1, 2, 3]:
            event = dict(Uniqueid=str(i), Channel='PJSIP/desk-0000000' + str(i))
            if i != 3:
                yield dict(event, Event='VarSet', Variable='PBX_SCOPED_RECORD', Value='1')
            if i == 2:
                yield dict(event, Event='Hangup')
            yield dict(event, Event='BridgeLeave')
            yield dict(event, Event='BridgeLeave')
    ami = MagicMock(action=AsyncMock(return_value={'Response': 'Success'}), events=events)
    handler = AMIHandler(odoo=MagicMock(), call_state=CallState(), recordings=None, managed=True)
    await ami_loop(handler, ami)
    ami.action.assert_awaited_once_with(dict(Action='StopMixMonitor', Channel='PJSIP/desk-00000001'), timeout=2)
    ami.action.reset_mock()
    await ami_loop(MagicMock(managed=False), ami)
    assert not ami.action.called


@pytest.mark.parametrize('first', [{'Response': 'Error'}, TimeoutError('no response')])
async def test_stop_retry_survives_restart_and_withholds_cross_bridge_audio(first, tmp_path):
    channel = dict(Uniqueid='1.123', Linkedid='1.123', Channel='PJSIP/desk-00000001')
    cache = tmp_path / 'channels.json'
    audio = '/var/spool/asterisk/monitor/1.123.wav'

    async def before():
        yield dict(channel, Event='Newchannel')
        yield dict(channel, Event='VarSet', Variable='PBX_SCOPED_RECORD', Value='1')
        yield dict(channel, Event='VarSet', Variable='MIXMONITOR_FILENAME', Value=audio)
        yield dict(channel, Event='BridgeLeave')

    async def after():
        yield dict(channel, Event='BridgeEnter')
        yield dict(channel, Event='BridgeLeave')
        yield dict(channel, Event='Hangup')

    uploads = MagicMock()
    odoo = MagicMock()
    ami = MagicMock(events=before, action=AsyncMock(side_effect=[first, {'Response': 'Success'}]))
    handler = AMIHandler(odoo=odoo, call_state=CallState(path=cache), recordings=uploads, managed=True)
    await ami_loop(handler, ami)
    assert handler.call_state.get('1.123').stop_pending
    assert handler.call_state.get('1.123').recording_path == audio
    ami.events = after
    handler = AMIHandler(odoo=odoo, call_state=CallState(path=cache), recordings=uploads, managed=True)
    await ami_loop(handler, ami)
    assert ami.action.await_count == 2
    assert odoo.enqueue_event.call_args.args[0]['Event'] == 'Hangup'
    uploads.schedule.assert_not_called()


def test_stopped_event_confirms_recording_before_another_bridge():
    state = CallState()
    channel = dict(Uniqueid='1.234', Channel='PJSIP/desk-00000002')
    state.scoped_recording(dict(channel, Event='VarSet', Variable='PBX_SCOPED_RECORD', Value='1'))
    state.on_event(dict(channel, Event='VarSet', Variable='MIXMONITOR_FILENAME', Value='voice.wav'))
    assert state.scoped_recording(dict(channel, Event='BridgeLeave')) == channel['Channel']
    assert not state.pop_recording('1.234')
    state.scoped_recording(dict(channel, Event='MixMonitorStop'))
    assert not state.scoped_recording(dict(channel, Event='BridgeEnter'))
    assert state.pop_recording('1.234') == 'voice.wav'


@pytest.mark.parametrize('transfer_first', [True, False])
async def test_stop_response_cannot_overtake_a_queued_transfer(transfer_first):
    channel = dict(Uniqueid='1700.1', Linkedid='1700.1', Channel='PJSIP/desk-00000001')
    ami = AMIClient('localhost', 5038, 'test', 'test')
    ami.is_connected = True
    uploads = MagicMock()
    handler = AMIHandler(odoo=MagicMock(), call_state=CallState(), recordings=uploads, managed=True)

    async def send(action):
        if transfer_first:
            ami._dispatch(dict(channel, Event='BridgeEnter', BridgeUniqueid='second'))
        ami._dispatch(dict(ActionID=action['ActionID'], Response='Success'))
        ami._dispatch(dict(channel, Event='MixMonitorStop'))
        if not transfer_first:
            ami._dispatch(dict(channel, Event='BridgeEnter', BridgeUniqueid='second'))
        ami._dispatch(dict(channel, Event='Hangup'))

    ami._send_action = send
    ami._dispatch(dict(channel, Event='Newchannel'))
    ami._dispatch(dict(channel, Event='VarSet', Variable='PBX_SCOPED_RECORD', Value='1'))
    ami._dispatch(dict(channel, Event='VarSet', Variable='MIXMONITOR_FILENAME', Value='1700.1.wav'))
    ami._dispatch(dict(channel, Event='BridgeEnter', BridgeUniqueid='first'))
    ami._dispatch(dict(channel, Event='BridgeLeave', BridgeUniqueid='first'))
    task = asyncio.create_task(ami_loop(handler, ami))
    try:
        for _ in range(100):
            await asyncio.sleep(0)
            if handler.forwarded_count and not handler.call_state.get('1700.1'):
                break
        assert handler.odoo.enqueue_event.call_args.args[0]['Event'] == 'Hangup'
        if transfer_first:
            uploads.schedule.assert_not_called()
        else:
            uploads.schedule.assert_called_once_with('1700.1', '1700.1.wav')
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_whole_call_hangup_reports_an_ami_gap_before_upload(tmp_path):
    channel = dict(Uniqueid='outside', Linkedid='outside', Channel='PJSIP/provider-5-0001')
    async def stream():
        yield dict(channel, Event='Newchannel')
        yield dict(channel, Event='VarSet', Variable='MIXMONITOR_FILENAME', Value='outside.wav')
        yield {'_session_start': True}
        yield dict(channel, Event='Hangup')
        yield dict(channel, Event='Newchannel', Uniqueid='next', Linkedid='next')
        yield dict(channel, Event='Hangup', Uniqueid='next', Linkedid='next')

    handler = AMIHandler(odoo=MagicMock(), call_state=CallState(path=tmp_path / 'channels.json'),
                         recordings=MagicMock(), managed=True)
    await ami_loop(handler, MagicMock(events=stream))
    ends = [call.args[0] for call in handler.odoo.enqueue_event.call_args_list if call.args[0]['Event'] == 'Hangup']
    assert ends[0]['PBXInterrupted'] is True
    assert 'PBXInterrupted' not in ends[1]
    handler.recordings.schedule.assert_called_once_with('outside', 'outside.wav')


def test_ami_reconnect_withholds_unconfirmed_selective_recordings_only(tmp_path):
    path = tmp_path / 'channels.json'
    state = CallState(path=path)
    state.scoped_recording(dict(Uniqueid='desk', Event='VarSet', Variable='PBX_SCOPED_RECORD', Value='1'))
    for sid in ('desk', 'regular'):
        state.on_event(dict(Uniqueid=sid, Event='VarSet', Variable='MIXMONITOR_FILENAME', Value=sid + '.wav'))
    state.interrupt_recordings()
    restored = CallState(path=path)
    assert not restored.pop_recording('desk')
    assert restored.get('regular').interrupted
    assert restored.pop_recording('regular') == 'regular.wav'
