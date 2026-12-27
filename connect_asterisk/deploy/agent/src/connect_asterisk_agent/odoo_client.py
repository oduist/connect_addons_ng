"""HTTP client for the paired Odoo + a batched event outbox.

Talks to /asterisk/webhook/* and /asterisk/api/* on Odoo, authenticated
with the shared ``asterisk_agent_token`` carried as ``Authorization:
Bearer <token>``. Events are batched (size/time window) into single
POSTs; when Odoo is down the queue grows in memory and the reconciler
heals whatever overflows.
"""
from __future__ import annotations

import asyncio
import logging
import json
import sqlite3
from typing import Any

import httpx

logger = logging.getLogger(__name__)

OUTBOX_MAX = 10000
SEND_FAIL_DELAY = 5.0
REQUEST_TIMEOUT = 15.0
FLUSH_TIMEOUT = 3.0


class OdooClient:
    def __init__(self, base_url: str, token: str,
                 batch_size: int = 50, batch_window: float = 0.2):
        self.base = base_url.rstrip("/")
        self.token = token
        self.batch_size = batch_size
        self.batch_window = batch_window
        self._http: httpx.AsyncClient | None = None
        self._outbox: asyncio.Queue[dict] = asyncio.Queue(maxsize=OUTBOX_MAX)
        self._batch: list[dict] = []  # taken from the outbox, not acknowledged
        self.last_call_ok: bool = False

    # ------------------------------------------------------------------
    # HTTP plumbing
    # ------------------------------------------------------------------

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(
                base_url=self.base,
                headers={"Authorization": "Bearer " + self.token},
                timeout=REQUEST_TIMEOUT,
            )
        return self._http

    async def _flush(self) -> None:
        """Deliver what the cancelled worker left behind. The registry already
        forgot these channels, so a restart cannot recover their hangups."""
        events, self._batch = self._batch, []
        while not self._outbox.empty():
            events.append(self._outbox.get_nowait())
        if not events:
            return
        try:
            if not self.last_call_ok:
                raise ConnectionError("Odoo is unavailable")
            async with asyncio.timeout(FLUSH_TIMEOUT):
                for start in range(0, len(events), self.batch_size):
                    await self.post("/asterisk/webhook/events",
                                    events[start:start + self.batch_size])
        except Exception as exc:
            logger.warning("Events may be lost on shutdown (%s)", type(exc).__name__)

    async def close(self) -> None:
        await self._flush()
        if self._http is not None:
            try:
                await self._http.aclose()
            except Exception:
                pass
            self._http = None

    async def get(self, path: str) -> Any:
        try:
            resp = await self._client().get(path)
            resp.raise_for_status()
            self.last_call_ok = True
            return resp.json() if resp.content else None
        except Exception:
            self.last_call_ok = False
            raise

    async def post(self, path: str, payload: Any = None) -> Any:
        try:
            resp = await self._client().post(path, json=payload)
            resp.raise_for_status()
            self.last_call_ok = True
            return resp.json() if resp.content else None
        except Exception:
            self.last_call_ok = False
            raise

    async def put_file(self, path: str, data: bytes) -> Any:
        try:
            resp = await self._client().put(
                path, content=data,
                headers={"Content-Type": "application/octet-stream"})
            resp.raise_for_status()
            # Only the Odoo acknowledgement permits local audio deletion.
            if resp.status_code != 200 or resp.content != b"OK":
                raise ValueError("Missing Odoo media acknowledgement")
            self.last_call_ok = True
            return resp.text
        except Exception:
            self.last_call_ok = False
            raise

    # ------------------------------------------------------------------
    # Batched event forwarding
    # ------------------------------------------------------------------

    def enqueue_event(self, event: dict) -> None:
        """Queue an AMI event for delivery. Drops the oldest when full —
        the reconciliation loop emits synthetic hangups for anything the
        webhook never saw."""
        try:
            self._outbox.put_nowait(event)
        except asyncio.QueueFull:
            try:
                self._outbox.get_nowait()
            except asyncio.QueueEmpty:
                pass
            try:
                self._outbox.put_nowait(event)
            except asyncio.QueueFull:
                logger.error("Event outbox saturated; event dropped")

    def outbox_depth(self) -> int:
        return self._outbox.qsize()

    async def _collect_batch(self) -> list[dict]:
        self._batch = batch = []
        batch.append(await self._outbox.get())
        deadline = asyncio.get_running_loop().time() + self.batch_window
        while len(batch) < self.batch_size:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            try:
                batch.append(await asyncio.wait_for(
                    self._outbox.get(), timeout=remaining))
            except asyncio.TimeoutError:
                break
        return batch

    async def outbox_worker(self) -> None:
        """Background task: drain the outbox in batches, retry on errors."""
        while True:
            batch = await self._collect_batch()
            while True:
                try:
                    await self.post("/asterisk/webhook/events", batch)
                    self._batch = []
                    logger.debug("Forwarded %d event(s) to Odoo", len(batch))
                    break
                except Exception as exc:
                    logger.warning(
                        "Event batch POST failed (%s); retrying in %ss",
                        exc, SEND_FAIL_DELAY)
                    await asyncio.sleep(SEND_FAIL_DELAY)


class PersistentClient(OdooClient):
    """Single writer and ordered replay. Handlers in Odoo tolerate retries."""

    def __init__(self, *args, spool="/var/lib/connect-asterisk/events.sqlite", **kwargs):
        super().__init__(*args, **kwargs)
        self.db = sqlite3.connect(spool, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, payload TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS announcements (ref TEXT PRIMARY KEY)")
        self.pending = asyncio.Event()
        self.pending.set()

    def reserve_announcement(self, ref):
        return self.db.execute("INSERT OR IGNORE INTO announcements(ref) VALUES (?)", (ref,)).rowcount == 1

    def enqueue_event(self, event):
        self.db.execute("INSERT INTO events(payload) VALUES (?)", (json.dumps(event),))
        self.pending.set()

    def outbox_depth(self):
        return self.db.execute("SELECT COUNT(*) FROM events").fetchone()[0]

    async def outbox_worker(self):
        while True:
            await self.pending.wait()
            await asyncio.sleep(self.batch_window)
            try:
                # A transient SQLite error must not end the only delivery task.
                rows = self.db.execute(
                    "SELECT id, payload FROM events ORDER BY id LIMIT ?", (self.batch_size,)).fetchall()
                if not rows:
                    self.pending.clear()
                    continue
                reply = await self.post("/asterisk/webhook/events", [json.loads(row[1]) for row in rows])
                if not reply or not reply.get("ok"):
                    raise ValueError("Missing acknowledgement")
                self.db.execute("DELETE FROM events WHERE id <= ?", (rows[-1][0],))
            except Exception as exc:
                logger.warning("Events pending (%s)", type(exc).__name__)
                await asyncio.sleep(SEND_FAIL_DELAY)

    async def close(self):
        self.db.close()
        await super().close()
