"""Reconciliation, recording preferences and upload retries without a live PBX."""
import asyncio
import signal
import socket
from unittest.mock import AsyncMock, MagicMock

from fastapi import FastAPI
import httpx
from pydantic import ValidationError
import pytest

from connect_asterisk_agent import __main__ as agent, recordings
from connect_asterisk_agent.ami import AMIClient
from connect_asterisk_agent.ami_handler import AMIHandler
from connect_asterisk_agent.call_state import CallState
from connect_asterisk_agent.config import AgentSettings, load_runtime_cache, save_runtime_cache
from connect_asterisk_agent.reconciler import Reconciler


def _reconciler(tmp_path):
    settings = AgentSettings(odoo_url="https://odoo.invalid", agent_token="test",
                             state_path=str(tmp_path / "state.json"))
    client = MagicMock()
    state = CallState()
    uploader = recordings.RecordingUploader(client, settings.state_path)
    handler = AMIHandler(client, state, uploader)
    ami = AMIClient("localhost", 5038, "test", "test")
    ami.is_connected = True
    return Reconciler(settings, client, ami, handler, state)


async def test_http_drain_completes_inflight_request_and_preserves_signal_handler():
    app = FastAPI()
    entered, finish = asyncio.Event(), asyncio.Event()

    @app.get('/busy')
    async def busy():
        entered.set()
        await finish.wait()
        return {'result': 'saved'}

    settings = AgentSettings(odoo_url='https://odoo.invalid', agent_token='test',
                             http_bind_host='127.0.0.1', http_bind_port=0)
    server = agent.http_server(settings, app)
    original = signal.getsignal(signal.SIGTERM)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        sock.listen()
        url = f'http://127.0.0.1:{sock.getsockname()[1]}/busy'
        serving = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with httpx.AsyncClient(trust_env=False) as client:
                request = asyncio.create_task(client.get(url))
                await asyncio.wait_for(entered.wait(), 3)
                assert signal.getsignal(signal.SIGTERM) == original
                draining = asyncio.create_task(server.drain(serving))
                await asyncio.sleep(0)
                assert server.should_exit and not serving.done()
                finish.set()
                assert (await request).json() == {'result': 'saved'}
                await draining
                assert serving.done() and not serving.cancelled()
                serving.result()
        finally:
            finish.set()
            server.should_exit = True
            await asyncio.wait_for(serving, 4)


async def test_error_response_does_not_hang_up_live_calls(tmp_path):
    rec = _reconciler(tmp_path)
    rec.call_state.on_event({"Event": "Newchannel", "Uniqueid": "active"})

    async def send(action):
        rec.ami._dispatch({"Response": "Error", "Message": "Denied",
                           "ActionID": action["ActionID"]})

    rec.ami._send_action = send
    with pytest.raises(RuntimeError, match="Denied"):
        await rec._reconcile_channels()
    rec.odoo.enqueue_event.assert_not_called()
    assert rec.call_state.active_uniqueids() == {"active"}


async def test_completed_snapshot_only_closes_preexisting_channels(tmp_path):
    rec = _reconciler(tmp_path)
    rec.call_state.on_event({"Event": "Newchannel", "Uniqueid": "gone"})
    rec.call_state.get('gone').created_at = 0

    async def send(action):
        action_id = action["ActionID"]
        rec.ami._dispatch({"Response": "Success", "EventList": "start",
                           "ActionID": action_id})
        rec.call_state.on_event({"Event": "Newchannel", "Uniqueid": "new"})
        rec.ami._dispatch({"Event": "CoreShowChannelsComplete", "EventList": "Complete",
                           "ActionID": action_id})

    rec.ami._send_action = send
    await rec._reconcile_channels()
    rec.odoo.enqueue_event.assert_not_called()
    rec.handler.handle(await anext(rec.ami.events()))
    rec.odoo.enqueue_event.assert_called_once()
    assert rec.odoo.enqueue_event.call_args.args[0]["Uniqueid"] == "gone"
    assert rec.call_state.active_uniqueids() == {"new"}


async def test_snapshot_cannot_overtake_a_queued_transfer_or_hangup(tmp_path):
    rec = _reconciler(tmp_path)
    rec.handler = AMIHandler(rec.odoo, rec.call_state, MagicMock(), managed=True)
    ch = dict(Uniqueid='1700.2', Linkedid='1700.2', Channel='PJSIP/desk-00000002')
    rec.handler.handle(dict(ch, Event='Newchannel'))
    rec.call_state.scoped_recording(dict(ch, Event='VarSet', Variable='PBX_SCOPED_RECORD', Value='1'))
    rec.handler.handle(dict(ch, Event='VarSet', Variable='MIXMONITOR_FILENAME', Value='1700.2.wav'))
    for event in ('BridgeLeave', 'BridgeEnter', 'MixMonitorStop', 'Hangup'):
        rec.ami._dispatch(dict(ch, Event=event))
    rec.ami.action = AsyncMock(side_effect=[[], {'Response': 'Success'}])
    await rec._reconcile_channels()
    rec.handler.recordings.schedule.assert_not_called()
    task = asyncio.create_task(agent.ami_loop(rec.handler, rec.ami))
    try:
        for _ in range(10):
            await asyncio.sleep(0)
        assert not rec.call_state.get('1700.2')
        rec.handler.recordings.schedule.assert_not_called()
        ends = [c.args[0] for c in rec.odoo.enqueue_event.call_args_list if c.args[0]['Event'] == 'Hangup']
        assert len(ends) == 1
        assert ends[0].get('Cause-txt') != 'agent-reconciled'
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_recording_switch_applies_without_restart(tmp_path):
    rec = _reconciler(tmp_path)
    rec.odoo.get = AsyncMock(side_effect=[
        {"recordings_enabled": False}, {"recordings_enabled": True}])
    for uid in ("off", "on"):
        await rec._pull_config()
        rec.handler.handle({"Event": "VarSet", "Uniqueid": uid,
                            "Variable": "MIXMONITOR_FILENAME", "Value": "call.wav"})
        rec.handler.handle({"Event": "Hangup", "Uniqueid": uid})
    assert rec.handler.recordings._pending == {"on": "call.wav"}
    assert rec.ami.is_connected


async def test_growing_file_is_never_uploaded(tmp_path, monkeypatch):
    uploader = _reconciler(tmp_path).handler.recordings
    path = tmp_path / "call.wav"
    path.write_bytes(b"partial")
    monkeypatch.setattr(recordings, "STABLE_POLL_DELAY", 0)
    sizes = iter(range(recordings.STABLE_POLL_TRIES))
    monkeypatch.setattr(recordings.os.path, "getsize", lambda path: next(sizes))
    with pytest.raises(OSError):
        await uploader._upload("uid", str(path))
    uploader.odoo.put_file.assert_not_called()


async def test_missing_file_retried_without_blocking_next_upload(tmp_path, monkeypatch):
    uploader = _reconciler(tmp_path).handler.recordings
    uploader.upload_delay = 0
    monkeypatch.setattr(recordings, "RETRY_DELAY_START", 0.01)
    monkeypatch.setattr(recordings, "STABLE_POLL_DELAY", 0)
    late = tmp_path / "late.wav"
    ready = tmp_path / "ready.wav"
    ready.write_bytes(b"ready")
    done = asyncio.Event()

    async def put_file(path, data):
        if data == b"ready":
            late.write_bytes(b"late")
        else:
            done.set()

    uploader.odoo.put_file = AsyncMock(side_effect=put_file)
    uploader.schedule("late", str(late))
    uploader.schedule("ready", str(ready))
    task = asyncio.create_task(uploader.worker())
    try:
        await asyncio.wait_for(done.wait(), 2)
        assert uploader.uploaded_count == 2
        assert uploader.pending_count() == 0
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


async def test_live_local_recording_survives_ttl_and_reconciliation(tmp_path):
    rec = _reconciler(tmp_path)
    rec.handler.managed = True
    rec.handler.recordings = MagicMock()
    rec.call_state.ttl = 1
    control = dict(Channel="Local/+15550101001@from-internal-00000001;1",
                   Uniqueid="control", Linkedid="control")
    dial = dict(control, Channel=control["Channel"][:-1] + "2", Uniqueid="dial")
    path = "/var/spool/asterisk/monitor/dial.wav"
    rec.handler.handle(dict(control, Event="Newchannel"))
    rec.handler.handle(dict(dial, Event="Newchannel"))
    rec.handler.handle(dict(dial, Event="VarSet", Variable="MIXMONITOR_FILENAME", Value=path))
    rec.call_state.get("dial").created_at = 0
    rec.ami.action = AsyncMock(return_value=[dial])
    await rec._reconcile_channels()
    rec.handler.handle(dict(dial, Event="Hangup"))
    rec.handler.recordings.schedule.assert_called_once_with("dial", path)
    hangups = [c.args[0] for c in rec.odoo.enqueue_event.call_args_list if c.args[0]["Event"] == "Hangup"]
    assert len(hangups) == 1
    assert hangups[0]["Linkedid"] == "dial"


async def test_external_agent_forwards_events_and_stops_cleanly(tmp_path, monkeypatch):
    """Run the actual sidecar with an in-process HTTP transport and loopback AMI."""
    import json
    from connect_asterisk_agent import reconciler
    from connect_asterisk_agent.odoo_client import OdooClient

    delivered, closed, stop = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls, actions = [], []

    async def serve(reader, writer):
        try:
            writer.write(b"Asterisk Call Manager/11.0\r\n")
            while not reader.at_eof():
                block = await reader.readuntil(b"\r\n\r\n")
                headers = dict(line.split(": ", 1) for line in block.decode().strip().split("\r\n"))
                action = headers["Action"]
                actions.append(action)
                identifier = ("ActionID: " + headers["ActionID"] + "\r\n").encode()
                if action == "Login":
                    writer.write(b"Response: Success\r\n\r\n")
                    for event in (b"Newchannel", b"Hangup"):
                        writer.write(b"Event: " + event + b"\r\nUniqueid: 101.1\r\nLinkedid: 101.1\r\n"
                                     b"Channel: PJSIP/101-0001\r\n\r\n")
                elif action == "CoreShowChannels":
                    writer.write(b"Response: Success\r\nEventList: start\r\n" + identifier + b"\r\n")
                    writer.write(b"Event: CoreShowChannelsComplete\r\nEventList: Complete\r\n" + identifier + b"\r\n")
                else:
                    writer.write(b"Response: Success\r\n" + identifier + b"\r\n")
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionResetError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except ConnectionResetError:
                # The peer can stop with a loopback Ping reply in flight.
                # A reset before the requested shutdown is still a failure.
                assert stop.is_set()
            closed.set()

    async with await asyncio.start_server(serve, "127.0.0.1", 0) as listener:
        port = listener.sockets[0].getsockname()[1]
        settings = AgentSettings(odoo_url="https://odoo.invalid", agent_token="test",
                                 managed_pbx=False, http_bind_host="127.0.0.1",
                                 state_path=str(tmp_path / "state.json"), ami_host="127.0.0.1",
                                 ami_port=port, ami_user="phone", ami_password="session",
                                 ami_ping_interval=0.05, http_bind_port=0, event_batch_window=0.01)

        def reply(request):
            if request.method == 'GET':
                return httpx.Response(200, json={"events": ["Newchannel", "Hangup"],
                                                "recordings_enabled": False})
            if request.url.path.endswith("/events"):
                calls.extend(json.loads(request.content))
                if len(calls) >= 2:
                    delivered.set()
            return httpx.Response(200, json={"ok": True})

        async with httpx.AsyncClient(base_url=settings.odoo_url, transport=httpx.MockTransport(reply)) as http:
            monkeypatch.setattr(OdooClient, "_client", lambda _: http)
            monkeypatch.setattr(reconciler, "DEBOUNCE_DELAY", 0.02)
            task = asyncio.create_task(agent.run(settings, stop))
            try:
                async with asyncio.timeout(4):
                    await delivered.wait()
                    while not {"CoreShowChannels", "Ping"}.issubset(actions):
                        await asyncio.sleep(0.01)
            finally:
                stop.set()
                await asyncio.wait_for(task, 6)
        await asyncio.wait_for(closed.wait(), 2)
        assert [x["Event"] for x in calls] == ["Newchannel", "Hangup"]
        assert not json.loads((tmp_path / "state.channels.json").read_text())
        assert not json.loads((tmp_path / "config.json").read_text())["recordings_enabled"]


def test_startup_errors_and_cache_protect_credentials(tmp_path, monkeypatch):
    monkeypatch.delenv("ODOO_URL", raising=False)
    monkeypatch.setenv("AGENT_TOKEN", "synthetic-token")
    with pytest.raises(ValidationError) as error:
        AgentSettings()
    assert "synthetic-token" not in str(error.value)
    with pytest.raises(ValidationError):
        AgentSettings(odoo_url="https://odoo.invalid", agent_token="")
    path = tmp_path / "config.json"
    path.write_text("{}")
    path.chmod(0o644)
    save_runtime_cache(str(path), {"ami_password": "synthetic"})
    assert path.stat().st_mode & 0o777 == 0o600
    assert load_runtime_cache(str(path)) == {"ami_password": "synthetic"}
    assert list(tmp_path.iterdir()) == [path]


def test_recording_is_scheduled_when_the_event_queue_is_full():
    client, uploader, state = MagicMock(), MagicMock(), CallState()
    handler = AMIHandler(client, state, uploader)
    channel = dict(Uniqueid="1.1", Linkedid="1.1", Channel="PJSIP/101-00000001")
    handler.handle(dict(channel, Event="Newchannel"))
    handler.handle(dict(channel, Event="VarSet", Variable="MIXMONITOR_FILENAME", Value="/tmp/1.1.wav"))
    client.enqueue_event.side_effect = OSError("disk full")
    with pytest.raises(OSError):
        handler.handle(dict(channel, Event="Hangup"))
    uploader.schedule.assert_called_once_with("1.1", "/tmp/1.1.wav")
    assert state.get("1.1") is None
