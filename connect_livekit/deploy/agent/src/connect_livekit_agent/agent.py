"""LiveKit Agents worker entrypoint.

Registered under the agent name ``connect-livekit-agent`` (explicit
dispatch only, ADR-148). On dispatch it reads ``agent_id`` from the job
metadata, pulls the agent configuration from Odoo, builds an
AgentSession with the per-agent plugin cascade, runs the conversation
under a time limit and posts the transcript back to Odoo on close.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

from livekit import agents, api
from livekit.agents import Agent, JobContext, WorkerOptions

from .config import AgentSettings
from .odoo_client import OdooClient
from .session_factory import build_session
from .tools import build_tools
from . import transcript as transcript_mod

logger = logging.getLogger(__name__)

AGENT_NAME = "connect-livekit-agent"
# Rooms created by the Odoo "Call with Agent" wizard.
OUTBOUND_ROOM_PREFIX = "ai-out-"
ANSWER_TIMEOUT = 120.0
ANSWER_POLL_INTERVAL = 0.2


def _job_metadata(ctx: JobContext) -> dict:
    """Read dispatch metadata (job first, then the room)."""
    raw = ""
    if ctx.job and ctx.job.metadata:
        raw = ctx.job.metadata
    elif ctx.room and ctx.room.metadata:
        raw = ctx.room.metadata
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except ValueError:
        logger.warning("Invalid dispatch metadata: %r", raw)
        return {}


def _find_sip_channel_sid(ctx: JobContext) -> str:
    """The SIP participant's call id is the connect.channel sid."""
    for participant in ctx.room.remote_participants.values():
        attrs = participant.attributes or {}
        if attrs.get("sip.callID"):
            return attrs["sip.callID"]
    return ""


async def _speak(session, config: dict, text: str):
    if config.get("mode") == "realtime":
        # OpenAI Realtime has no separate TTS plugin for session.say().
        await session.generate_reply(instructions="Say exactly: " + text)
    else:
        await session.say(text)


async def _wait_for_answer(ctx: JobContext) -> bool:
    """Wait until the dialed SIP participant answers.

    livekit-sip joins the room and publishes audio before it dials, so only
    the call status attribute tells ringing from a conversation.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + ANSWER_TIMEOUT
    dialed = False
    while loop.time() < deadline and ctx.room.isconnected():
        statuses = [
            participant.attributes.get("sip.callStatus")
            for participant in list(ctx.room.remote_participants.values())
            if (participant.attributes or {}).get("sip.callID")]
        if any(not status or status == "active" for status in statuses):
            return True
        if statuses:
            dialed = True
        elif dialed:
            return False
        await asyncio.sleep(ANSWER_POLL_INTERVAL)
    return False


async def _close_room(ctx: JobContext):
    try:
        await ctx.api.room.delete_room(
            api.DeleteRoomRequest(room=ctx.room.name))
    except Exception as exc:
        # Normally the room is already gone after the caller hung up.
        logger.info("Room %s was not deleted: %s", ctx.room.name, exc)


async def _start_recording(ctx: JobContext):
    try:
        await ctx.api.egress.start_room_composite_egress(
            api.RoomCompositeEgressRequest(
                room_name=ctx.room.name,
                audio_only=True,
                file_outputs=[api.EncodedFileOutput(
                    file_type=api.EncodedFileType.OGG,
                    filepath="/out/{room_name}-{time}",
                )],
            ))
    except Exception:
        logger.exception("Could not start recording for %s", ctx.room.name)


async def entrypoint(ctx: JobContext, settings: AgentSettings | None = None):
    # No settings argument when called by the worker runtime: job
    # processes are spawned via forkserver, so the entrypoint must be a
    # picklable module-level function and settings are rebuilt from the
    # environment inside the child process.
    settings = settings or AgentSettings()
    odoo = OdooClient(settings.odoo_url, settings.agent_token)

    await ctx.connect()
    deliver_transcript = None
    try:
        await odoo.post_heartbeat()
        metadata = _job_metadata(ctx)
        agent_id = metadata.get("agent_id")
        if not agent_id:
            logger.error("Dispatch without agent_id; closing room.")
            return

        config = await odoo.get_agent_config(int(agent_id))
        tool_token = config.get("tool_token") or ""

        # The SIP participant may connect slightly after the agent; resolve
        # the channel sid lazily so tools always see the current value.
        channel_sid_holder = {"sid": _find_sip_channel_sid(ctx)}

        def get_channel_sid() -> str:
            if not channel_sid_holder["sid"]:
                channel_sid_holder["sid"] = _find_sip_channel_sid(ctx)
            return channel_sid_holder["sid"]

        tools = build_tools(
            odoo, int(agent_id), tool_token,
            config.get("tools") or [], get_channel_sid)

        instructions = config.get("instructions") or ""
        dynamic = metadata.get("dynamic_variables") or {}
        if dynamic:
            instructions += "\n\nKnown caller details: " + json.dumps(dynamic)

        session = build_session(config, settings)
        agent = Agent(instructions=instructions, tools=tools)

        room_name = ctx.room.name
        # Outbound calls dispatch the agent before the callee is dialed.
        if (room_name.startswith(OUTBOUND_ROOM_PREFIX)
                and not await _wait_for_answer(ctx)):
            logger.info("Call in %s was not answered.", room_name)
            return
        # Remember it now: the participant is gone once the caller hangs up.
        get_channel_sid()

        time_limit = int(config.get("time_limit_secs") or 1800)
        delivery = {"done": False}
        delivery_lock = asyncio.Lock()
        started_at = time.monotonic()

        async def deliver_transcript():
            # Runs at the end of the call and again as a shutdown callback,
            # which retries a failed or cancelled first attempt.
            async with delivery_lock:
                if delivery["done"]:
                    return
                try:
                    if "payload" not in delivery:
                        delivery["payload"] = transcript_mod.build_payload(
                            room_name=room_name,
                            channel_sid=get_channel_sid(),
                            history=getattr(session, "history", None),
                            duration_secs=time.monotonic() - started_at,
                        )
                    await odoo.post_transcript(
                        int(agent_id), tool_token, delivery["payload"])
                    delivery["done"] = True
                except Exception as exc:
                    logger.exception("Transcript delivery failed: %s", exc)

        ctx.add_shutdown_callback(deliver_transcript)

        # A caller hanging up closes the session before the timeout.
        closed = asyncio.Event()
        session.on("close", lambda *_: closed.set())
        if config.get("record_calls"):
            await _start_recording(ctx)
        await session.start(agent=agent, room=ctx.room)
        greeting = config.get("greeting")
        if greeting:
            await _speak(session, config, greeting)
        remaining = max(0, time_limit - (time.monotonic() - started_at))
        try:
            await asyncio.wait_for(closed.wait(), timeout=remaining)
        except asyncio.TimeoutError:
            try:
                await asyncio.wait_for(
                    _speak(session, config, "Thank you for calling. Goodbye!"),
                    timeout=5)
            except Exception as exc:
                logger.warning("Goodbye was not completed: %r", exc)
    finally:
        # The carrier leg must not continue without the agent, whether the
        # call ended normally, timed out or the agent failed to start.
        await _close_room(ctx)
        if deliver_transcript:
            await deliver_transcript()
        await ctx.room.disconnect()


def run(settings: AgentSettings | None = None):
    settings = settings or AgentSettings()
    logging.basicConfig(level=settings.log_level.upper())

    # Mark the worker alive in Odoo right away; per-job heartbeats keep
    # the marker fresh afterwards.
    if settings.odoo_url:
        OdooClient(settings.odoo_url, settings.agent_token) \
            .post_heartbeat_sync()

    agents.cli.run_app(WorkerOptions(
        entrypoint_fnc=entrypoint,
        agent_name=AGENT_NAME,
        ws_url=settings.livekit_url,
        api_key=settings.livekit_api_key,
        api_secret=settings.livekit_api_secret,
    ))
