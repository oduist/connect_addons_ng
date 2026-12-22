"""Reconciliation, recording preferences and upload retries without a live PBX."""
import asyncio
import signal
import socket
from unittest.mock import AsyncMock, MagicMock

from fastapi import FastAPI
import httpx
import pytest

from connect_asterisk_agent import __main__ as agent, recordings
from connect_asterisk_agent.ami import AMIClient
from connect_asterisk_agent.ami_handler import AMIHandler
from connect_asterisk_agent.call_state import CallState
from connect_asterisk_agent.config import AgentSettings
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

    async def send(action):
        action_id = action["ActionID"]
        rec.ami._dispatch({"Response": "Success", "EventList": "start",
                           "ActionID": action_id})
        rec.call_state.on_event({"Event": "Newchannel", "Uniqueid": "new"})
        rec.ami._dispatch({"Event": "CoreShowChannelsComplete", "EventList": "Complete",
                           "ActionID": action_id})

    rec.ami._send_action = send
    await rec._reconcile_channels()
    rec.odoo.enqueue_event.assert_called_once()
    assert rec.odoo.enqueue_event.call_args.args[0]["Uniqueid"] == "gone"
    assert rec.call_state.active_uniqueids() == {"new"}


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
