"""Worker wiring tests (no LiveKit server needed)."""
import asyncio
import pickle
from unittest.mock import AsyncMock, MagicMock, patch

from connect_livekit_agent import agent


def test_entrypoint_is_picklable():
    # Job processes are spawned via forkserver: the entrypoint handed to
    # WorkerOptions must be a module-level function, not a closure —
    # otherwise every job fails with "Can't get local object".
    assert "<locals>" not in agent.entrypoint.__qualname__
    pickle.dumps(agent.entrypoint)


def test_realtime_recording_timeout_and_delivery():
    ctx = MagicMock()
    ctx.job.metadata = '{"agent_id": 7}'
    ctx.room.name = "ai-out-test"
    ctx.room.remote_participants = {}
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
