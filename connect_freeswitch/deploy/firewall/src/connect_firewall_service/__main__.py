"""Service entry point.

Bootstraps:
  * the kernel-level firewall baseline (ipsets + iptables chain);
  * the ESL listener that translates SIP REGISTER events into ipset moves;
  * the Odoo HTTP client + outbox worker for event reporting;
  * the Reconciler (initial + on-demand + periodic state pulls from Odoo);
  * the HTTP server (Bearer for Odoo, basic-auth for the dashboard);
  * a heartbeat loop that pings Odoo on a configurable interval.
"""
from __future__ import annotations

import asyncio
import logging
import signal
import time
from contextlib import nullcontext, suppress

import click
import uvicorn

from . import __version__
from .config import (
    ServiceSettings,
    apply_cache_to_settings,
    load_runtime_cache,
)
from .constants import (
    IPSET_AUTHENTICATED,
    IPSET_BANNED,
)
from . import ipset_manager
from .esl import ESLClient
from .esl_handler import ESLHandler
from .event_bus import EventBus
from .http_server import build_app
from .odoo_client import OdooClient, odoo_datetime
from .reconciler import Reconciler

logger = logging.getLogger("connect_firewall_service")

# ESL needs the CUSTOM event-class first, then the specific subclasses
# we care about. Listing them explicitly keeps the bus quiet and avoids
# missing events that some sofia builds do not deliver under a bare
# ``events plain CUSTOM`` subscription.
ESL_SUBSCRIPTIONS = (
    "CUSTOM",
    "sofia::pre_register",
    "sofia::register_attempt",
    "sofia::register",
    "sofia::register_failure",
    "sofia::expire",
    "sofia::wrong_call_state",
)

# How often the heartbeat loop checks whether the next report is due.
HEARTBEAT_POLL_SECONDS = 5.0


def setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # Quiet down very noisy libraries even at DEBUG level.
    for name in ("httpcore", "httpcore.http11", "httpcore.connection", "httpx"):
        logging.getLogger(name).setLevel(logging.INFO)


async def esl_loop(handler: ESLHandler, client: ESLClient) -> None:
    async for event in client.events():
        # Trace at DEBUG so a quick log peek shows exactly which subclass
        # arrived; spec is "Event-Name / Event-Subclass: from-user".
        logger.debug(
            "ESL recv: %s / %s (from=%s, contact=%s, auth-result=%s)",
            event.get("Event-Name"),
            event.get("Event-Subclass"),
            event.get("from-user") or event.get("username"),
            event.get("contact"),
            event.get("auth-result"),
        )
        try:
            handler.handle(event)
        except Exception:
            logger.exception("ESL handler error")


async def heartbeat_loop(settings: ServiceSettings, odoo: OdooClient,
                         esl_client: ESLClient, reconciler: Reconciler,
                         started_at: float) -> None:
    while True:
        try:
            bans = ipset_manager.list_entries_all_families(IPSET_BANNED)
            auth = ipset_manager.list_entries_all_families(IPSET_AUTHENTICATED)
            payload = {
                "version": __version__,
                "esl_connected": esl_client.is_connected,
                "bans_count": len(bans),
                "authenticated_count": len(auth),
                "uptime_seconds": int(time.time() - started_at),
            }
            if reconciler.last_sync_at is not None:
                payload["last_sync_at"] = odoo_datetime(reconciler.last_sync_at)
            await odoo.post("/heartbeat", payload)
        except Exception as exc:
            logger.debug("Heartbeat failed: %s", exc)
        # Sleep in short steps: a shorter interval saved in Odoo must apply now,
        # not after the old one ends, or Odoo shows the agent as offline.
        sent_at = time.monotonic()
        while time.monotonic() - sent_at < max(15, settings.firewall_heartbeat_interval):
            await asyncio.sleep(HEARTBEAT_POLL_SECONDS)


async def run(settings: ServiceSettings) -> None:
    logger.info(
        "connect-firewall-service %s starting (Odoo=%s, ESL=%s:%s, enabled=%s)",
        __version__, settings.odoo_url,
        settings.fs_esl_host, settings.fs_esl_port,
        settings.firewall_enabled,
    )

    odoo = OdooClient(
        base_url=settings.odoo_url, token=settings.agent_token,
    )

    reconciler = Reconciler(settings=settings, odoo=odoo)
    # Apply cached settings before the first sync. No cache means the
    # operator's intent is unknown, so leave existing rules untouched.
    if "firewall_enabled" in settings.model_fields_set:
        try:
            reconciler.apply_baseline()
        except Exception:
            logger.exception("Could not restore the cached firewall settings")
    reconciler.trigger("all")

    event_bus = EventBus()
    handler = ESLHandler(odoo=odoo, event_bus=event_bus, settings=settings)
    esl_client = ESLClient(
        host=settings.fs_esl_host,
        port=settings.fs_esl_port,
        password=settings.fs_esl_password,
        subscriptions=ESL_SUBSCRIPTIONS,
    )

    started_at = time.time()
    app = build_app(settings, reconciler, odoo, esl_client, event_bus, started_at)

    # Own the uvicorn server so the shutdown path can drive its graceful
    # stop directly. timeout_graceful_shutdown bounds how long uvicorn waits
    # for in-flight connections: the SSE /firewall/events stream is
    # long-lived and would otherwise hold shutdown open indefinitely (the
    # dashboard reconnects on its own, so a force-close after a few seconds
    # is fine).
    http_config = uvicorn.Config(
        app,
        host=settings.http_bind_host,
        port=settings.http_bind_port,
        # Uvicorn refuses level names it does not know, such as "WARN".
        log_level=logger.getEffectiveLevel(),
        access_log=False,
        timeout_graceful_shutdown=5,
    )
    http_server = uvicorn.Server(http_config)
    # We install our own SIGTERM/SIGINT handlers below; keep uvicorn from
    # replacing them with its own (its handler would trap the signal and
    # race our stop-event, breaking the coordinated shutdown).
    http_server.capture_signals = nullcontext

    def _log_task_exception(task: asyncio.Task) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error("Task %s crashed: %s", task.get_name(), exc, exc_info=exc)

    tasks = [
        asyncio.create_task(odoo.outbox_worker(), name="outbox"),
        asyncio.create_task(esl_loop(handler, esl_client), name="esl"),
        asyncio.create_task(
            heartbeat_loop(settings, odoo, esl_client, reconciler, started_at),
            name="heartbeat",
        ),
        asyncio.create_task(reconciler.run(), name="reconciler"),
    ]
    http_task = asyncio.create_task(http_server.serve(), name="http")
    for t in (*tasks, http_task):
        t.add_done_callback(_log_task_exception)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    logger.info("running — waiting for signal")
    await stop.wait()

    logger.info("shutting down")
    # Ask uvicorn to unwind its own lifespan cleanly: should_exit makes
    # serve() return after emitting the ASGI lifespan.shutdown event, so the
    # lifespan task is never cancelled mid-receive() — which is exactly what
    # produced the CancelledError traceback on every stop. The background
    # loops are plain infinite tasks, so cancelling them is quiet.
    http_server.should_exit = True
    with suppress(asyncio.CancelledError, Exception):
        await http_task
    for task in tasks:
        task.cancel()
    for task in tasks:
        with suppress(asyncio.CancelledError, Exception):
            await task
    await odoo.close()


@click.command()
def main() -> None:
    settings = ServiceSettings()
    setup_logging(settings.log_level)

    cache = load_runtime_cache(settings.config_cache_path)
    if cache:
        apply_cache_to_settings(settings, cache)
        logger.info("Loaded runtime cache from %s", settings.config_cache_path)

    asyncio.run(run(settings))


if __name__ == "__main__":
    main()
