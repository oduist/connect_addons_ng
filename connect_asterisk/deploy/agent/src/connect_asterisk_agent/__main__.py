"""Agent entry point.

Bootstraps:
  * the AMI client (persistent connection, reconnect, keepalive);
  * the event pipeline (filter → trim → batched POST to Odoo webhooks);
  * the recording uploader;
  * the reconciler (config pull + CoreShowChannels healing);
  * the HTTP server for Odoo-initiated actions;
  * a heartbeat loop reporting agent status to Odoo.
"""
from __future__ import annotations

import asyncio
import logging
import signal
import time
from contextlib import nullcontext, suppress
from pathlib import Path

import click
import uvicorn

from . import __version__
from .ami import AMIClient
from .ami_handler import AMIHandler
from .call_state import CallState
from .config import (
    AgentSettings,
    apply_cache_to_settings,
    load_runtime_cache,
)
from .constants import AMI_EVENT_MASK, DEFAULT_EVENTS
from .http_server import build_app
from .odoo_client import OdooClient
from .recordings import RecordingUploader
from .reconciler import Reconciler

logger = logging.getLogger("connect_asterisk_agent")


def setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    for name in ("httpcore", "httpcore.http11", "httpcore.connection",
                 "httpx"):
        logging.getLogger(name).setLevel(logging.INFO)


async def ami_loop(handler: AMIHandler, ami: AMIClient) -> None:
    async for event in ami.events():
        if handler.managed:
            if event.get("_session_start") is True:
                handler.call_state.interrupt_recordings()
                continue
            try:
                phone = handler.call_state.scoped_recording(event)
                if phone:
                    reply = await ami.action(dict(Action="StopMixMonitor", Channel=phone), timeout=2)
                    if isinstance(reply, dict) and reply.get("Response") == "Success":
                        handler.call_state.acknowledge_stop(event["Uniqueid"])
                    else:
                        logger.warning("StopMixMonitor not acknowledged on %s", phone)
            except Exception:
                logger.exception("Could not confirm the end of a bridge recording")
        try:
            handler.handle(event)
        except Exception:
            logger.exception("AMI handler error")


async def heartbeat_loop(settings: AgentSettings, odoo: OdooClient,
                         ami: AMIClient, started_at: float) -> None:
    while True:
        try:
            await odoo.post("/asterisk/webhook/heartbeat", {
                "version": __version__,
                "ami_connected": ami.is_connected,
                "asterisk_banner": ami.asterisk_banner,
                "uptime_seconds": int(time.time() - started_at),
                "queue_depth": odoo.outbox_depth(),
            })
        except Exception as exc:
            logger.debug("Heartbeat failed: %s", exc)
        await asyncio.sleep(max(15, settings.heartbeat_interval))


class AgentServer(uvicorn.Server):
    """The agent owns the signals for all tasks, including the ASGI server."""

    def install_signal_handlers(self):
        # Uvicorn 0.27 and 0.28.
        pass

    def capture_signals(self):
        return nullcontext()

    async def drain(self, task):
        # Finish requests while AMI and the durable outbox are still available.
        self.should_exit = True
        _, pending = await asyncio.wait([task], timeout=5)
        if pending:
            logger.warning("HTTP shutdown timed out")


def http_server(settings: AgentSettings, app) -> AgentServer:
    return AgentServer(uvicorn.Config(
        app,
        host=settings.http_bind_host,
        port=settings.http_bind_port,
        # Uvicorn rejects unknown level names, setup_logging() does not.
        log_level=getattr(logging, settings.log_level.upper(), logging.INFO),
        access_log=False,
        timeout_graceful_shutdown=3,
    ))


def shutdown_event():
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    return stop


async def run(settings: AgentSettings, stop: asyncio.Event | None = None) -> None:
    if stop is None:
        stop = shutdown_event()
    logger.info(
        "connect-asterisk-agent %s starting (Odoo=%s, AMI=%s:%s)",
        __version__, settings.odoo_url,
        settings.ami_host, settings.ami_port,
    )

    if settings.managed_pbx:
        from .odoo_client import PersistentClient as Client
    else:
        Client = OdooClient
    odoo = Client(
        base_url=settings.odoo_url,
        token=settings.agent_token,
        batch_size=settings.event_batch_size,
        batch_window=settings.event_batch_window,
    )
    call_state = CallState(
        ttl=settings.call_state_ttl,
        path=Path(settings.state_path).with_suffix(".channels.json"),
    )
    recordings = None
    if settings.recordings_enabled:
        recordings = RecordingUploader(
            odoo=odoo,
            state_path=settings.state_path,
            upload_delay=settings.recording_upload_delay,
            max_mb=settings.recording_max_mb,
            retry_hours=settings.recording_retry_hours,
            delete_after_upload=settings.recording_delete_after_upload,
            managed=settings.managed_pbx,
            retention_days=settings.recording_retention_days,
            enabled=False,  # Wait for the first successful Odoo config pull.
        )
    events = tuple(
        e.strip() for e in settings.events.split(",") if e.strip()
    ) or DEFAULT_EVENTS
    if settings.managed_pbx:
        events += ("Pickup",)
    handler = AMIHandler(
        odoo=odoo,
        call_state=call_state,
        recordings=recordings,
        events=events,
        trace=settings.ami_trace,
        managed=settings.managed_pbx,
    )
    ami = AMIClient(
        host=settings.ami_host,
        port=settings.ami_port,
        username=settings.ami_user,
        secret=settings.ami_password,
        event_mask=AMI_EVENT_MASK + (",system" if settings.managed_pbx else ""),
        ping_interval=settings.ami_ping_interval,
    )
    reconciler = Reconciler(
        settings=settings, odoo=odoo, ami=ami,
        handler=handler, call_state=call_state,
    )

    async def _on_ami_connect() -> None:
        # Heal whatever happened while AMI was down.
        reconciler.trigger("channels")

    ami.on_connect = _on_ami_connect
    if settings.managed_pbx:
        ami.on_drop = call_state.lost_event
        ami.pbx_revision = reconciler.publisher.event_revision

    started_at = time.time()
    app = build_app(settings, ami, odoo, handler, call_state,
                    recordings, reconciler, started_at)

    def _log_task_exception(task: asyncio.Task) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error("Task %s crashed: %s",
                         task.get_name(), exc, exc_info=exc)

    server = http_server(settings, app)
    http = asyncio.create_task(server.serve(), name="http")
    tasks = [
        asyncio.create_task(ami.run(), name="ami"),
        asyncio.create_task(ami_loop(handler, ami), name="ami-events"),
        asyncio.create_task(odoo.outbox_worker(), name="outbox"),
        asyncio.create_task(
            heartbeat_loop(settings, odoo, ami, started_at),
            name="heartbeat"),
        asyncio.create_task(reconciler.run(), name="reconciler"),
        http,
    ]
    if settings.managed_pbx:
        from .pbx import voicemail_worker
        tasks.append(asyncio.create_task(handler.logs.run(odoo), name="pbx-logs"))
        tasks.append(asyncio.create_task(voicemail_worker(odoo), name="voicemail"))
    if recordings is not None:
        tasks.append(asyncio.create_task(
            recordings.worker(), name="recordings"))
        if recordings.retention_days:
            tasks.append(asyncio.create_task(recordings.retention_worker(), name="retention"))
    for task in tasks:
        task.add_done_callback(_log_task_exception)

    logger.info("running — waiting for signal")
    try:
        await stop.wait()
    finally:
        logger.info("shutting down")
        if settings.managed_pbx:
            reconciler.publisher.stopping = True
        await server.drain(http)
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError, Exception):
                await task
        if settings.managed_pbx:
            await reconciler.publisher.capture.close()
        await odoo.close()
        await ami.close()


@click.command()
def main() -> None:
    settings = AgentSettings()
    if settings.managed_pbx:
        raise SystemExit("Managed mode requires the Oduist PBX image entry point")
    setup_logging(settings.log_level)

    cache = load_runtime_cache(settings.config_path)
    if cache:
        # A local opt-out must prevent construction of the upload worker.
        cache.pop("recordings_enabled", None)
        apply_cache_to_settings(settings, cache)
        logger.info("Loaded runtime config cache")

    asyncio.run(run(settings))


if __name__ == "__main__":
    main()
