"""Worker wiring tests (no LiveKit server needed)."""
import asyncio
import pickle
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from connect_livekit_agent import agent


def test_entrypoint_is_picklable():
    # Job processes are spawned via forkserver: the entrypoint handed to
    # WorkerOptions must be a module-level function, not a closure —
    # otherwise every job fails with "Can't get local object".
    assert "<locals>" not in agent.entrypoint.__qualname__
    pickle.dumps(agent.entrypoint)


def _callee(status):
    return SimpleNamespace(
        attributes={"sip.callID": "SCL_1", "sip.callStatus": status})


def _context(room_name, metadata='{"agent_id": 7}'):
    ctx = MagicMock()
    ctx.job.metadata = metadata
    ctx.room.name = room_name
    ctx.room.remote_participants = {}
    ctx.connect = AsyncMock()
    ctx.room.disconnect = AsyncMock()
    ctx.api.room.delete_room = AsyncMock()
    return ctx


def test_realtime_recording_timeout_and_delivery():
    ctx = MagicMock()
    ctx.job.metadata = '{"agent_id": 7}'
    ctx.room.name = "ai-out-test"
    ctx.room.remote_participants = {"sip-callee": _callee("active")}
    ctx.connect = AsyncMock()
    ctx.room.disconnect = AsyncMock()
    ctx.api.room.delete_room = AsyncMock()
    ctx.api.egress.start_room_composite_egress = AsyncMock()
    session = MagicMock()
    session.start = AsyncMock()
    session.generate_reply = AsyncMock()
    session.history = {"items": [{"role": "user", "content": "Book a call"}]}
    client = AsyncMock()
    client.get_agent_config.return_value = {
        "mode": "realtime", "greeting": "Hello!", "record_calls": True,
        "time_limit_secs": 30, "tool_token": "token",
    }
    with patch.object(agent, "OdooClient", return_value=client), \
            patch.object(agent, "build_session", return_value=session), \
            patch.object(agent, "Agent"), patch.object(agent, "time") as clock:
        clock.monotonic.side_effect = [100, 130, 131]
        asyncio.run(agent.entrypoint(ctx, agent.AgentSettings()))
        asyncio.run(ctx.add_shutdown_callback.call_args.args[0]())
    session.say.assert_not_called()
    assert session.generate_reply.await_count == 2
    ctx.api.room.delete_room.assert_awaited_once()
    assert ctx.api.room.delete_room.await_args.args[0].room == "ai-out-test"
    req = ctx.api.egress.start_room_composite_egress.await_args.args[0]
    assert req.room_name == "ai-out-test" and req.audio_only
    assert req.file_outputs[0].filepath.startswith("/out/")
    client.post_transcript.assert_awaited_once()
    payload = client.post_transcript.await_args.args[2]
    assert payload["duration_secs"] == 31
    assert "Book a call" in payload["summary"]


def test_wait_for_answer_ignores_a_ringing_callee(monkeypatch):
    monkeypatch.setattr(agent, "ANSWER_POLL_INTERVAL", 0)
    ctx = _context("ai-out-test")

    async def run(steps):
        waiting = asyncio.create_task(agent._wait_for_answer(ctx))
        for step in steps:
            ctx.room.remote_participants = step
            for _ in range(3):
                await asyncio.sleep(0)
            if step and step["c"].attributes["sip.callStatus"] != "active":
                assert not waiting.done()
        return await waiting

    dialing, ringing, active = (
        {"c": _callee(s)} for s in ("dialing", "ringing", "active"))
    assert asyncio.run(run([{}, dialing, ringing, active]))
    assert not asyncio.run(run([{}, dialing, ringing, {}]))


def test_unanswered_call_never_starts_the_agent(monkeypatch):
    ctx = _context("ai-out-test")
    session = MagicMock(start=AsyncMock())
    client = AsyncMock()
    client.get_agent_config.return_value = {"greeting": "Hello!"}
    monkeypatch.setattr(agent, "OdooClient", lambda *_: client)
    monkeypatch.setattr(agent, "build_session", lambda *_: session)
    monkeypatch.setattr(agent, "Agent", MagicMock())
    monkeypatch.setattr(agent, "_wait_for_answer", AsyncMock(return_value=False))
    asyncio.run(agent.entrypoint(ctx, agent.AgentSettings()))
    session.start.assert_not_called()
    client.post_transcript.assert_not_called()
    ctx.api.room.delete_room.assert_awaited_once()


def test_failed_start_closes_the_room(monkeypatch):
    # Otherwise the caller stays on a silent line.
    ctx = _context("did-1-test")
    client = AsyncMock()
    client.get_agent_config.side_effect = RuntimeError("Odoo is down")
    monkeypatch.setattr(agent, "OdooClient", lambda *_: client)
    with pytest.raises(RuntimeError):
        asyncio.run(agent.entrypoint(ctx, agent.AgentSettings()))
    ctx.api.room.delete_room.assert_awaited_once()
    ctx.room.disconnect.assert_awaited_once()

    ctx = _context("did-1-test", metadata="")
    ctx.room.metadata = ""
    asyncio.run(agent.entrypoint(ctx, agent.AgentSettings()))
    ctx.api.room.delete_room.assert_awaited_once()


def test_shutdown_callback_retries_a_failed_transcript(monkeypatch):
    ctx = _context("did-1-test")
    ctx.room.remote_participants = {"caller": _callee("active")}
    session = MagicMock(start=AsyncMock(), history=None)
    # The caller hangs up right after the session starts.
    session.on = lambda _event, callback: callback()
    client = AsyncMock()
    client.get_agent_config.return_value = {}
    client.post_transcript.side_effect = [RuntimeError("timeout"), None]
    monkeypatch.setattr(agent, "OdooClient", lambda *_: client)
    monkeypatch.setattr(agent, "build_session", lambda *_: session)
    monkeypatch.setattr(agent, "Agent", MagicMock())
    asyncio.run(agent.entrypoint(ctx, agent.AgentSettings()))
    deliver = ctx.add_shutdown_callback.call_args.args[0]
    asyncio.run(deliver())
    asyncio.run(deliver())
    assert client.post_transcript.await_count == 2
    first, second = (c.args[2] for c in client.post_transcript.await_args_list)
    assert first == second and first["channel_sid"] == "SCL_1"
