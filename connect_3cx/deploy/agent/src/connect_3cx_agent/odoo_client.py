"""HTTP client for the paired Odoo + a batched event outbox.

Talks to /3cx/webhook/* and /3cx/api/* on Odoo, authenticated with the
shared ``threecx_api_key`` carried as ``Authorization: Bearer <token>``.
Events are batched (size/time window) into single POSTs; when Odoo is
down the queue grows in memory, up to OUTBOX_MAX events. Events still
undelivered at shutdown are kept on disk for the next start.
"""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

import httpx

from .config import write_private_json

logger = logging.getLogger(__name__)

OUTBOX_MAX = 10000
SEND_FAIL_DELAY = 5.0
MAX_REJECTIONS = 3
REQUEST_TIMEOUT = 15.0


def _is_rejected(exc: Exception) -> bool:
    """True when Odoo itself could not process an event, as opposed to an
    outage reported by a proxy."""
    if not isinstance(exc, httpx.HTTPStatusError):
        return False
    try:
        body = exc.response.json()
    except ValueError:
        return False
    return isinstance(body, dict) and body.get("error") == "processing_failed"


class OdooClient:
    def __init__(self, base_url: str, token: str,
                 batch_size: int = 50, batch_window: float = 0.2):
        self.base = base_url.rstrip("/")
        self.token = token
        self.batch_size = batch_size
        self.batch_window = batch_window
        self._http: httpx.AsyncClient | None = None
        self._outbox: asyncio.Queue[dict] = asyncio.Queue(maxsize=OUTBOX_MAX)
        self._batch: list[dict] = []  # collected, not yet accepted by Odoo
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

    async def close(self) -> None:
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
                headers={"Content-Type": "application/octet-stream"},
                timeout=60.0)
            resp.raise_for_status()
            self.last_call_ok = True
            return resp.text
        except Exception:
            self.last_call_ok = False
            raise

    # ------------------------------------------------------------------
    # Batched event forwarding
    # ------------------------------------------------------------------

    def enqueue_event(self, event: dict) -> None:
        """Queue a participant event for delivery. Drops the oldest when
        full."""
        try:
            self._outbox.put_nowait(event)
        except asyncio.QueueFull:
            self._outbox.get_nowait()
            self._outbox.put_nowait(event)
            logger.error("Event outbox full; oldest event dropped")

    def outbox_depth(self) -> int:
        return self._outbox.qsize() + len(self._batch)

    async def _collect_batch(self) -> None:
        self._batch.append(await self._outbox.get())
        deadline = asyncio.get_running_loop().time() + self.batch_window
        while len(self._batch) < self.batch_size:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            try:
                self._batch.append(await asyncio.wait_for(
                    self._outbox.get(), timeout=remaining))
            except asyncio.TimeoutError:
                break

    async def outbox_worker(self) -> None:
        """Background task: drain the outbox in batches, retry on errors."""
        while True:
            await self._collect_batch()
            await self._deliver_batch()

    async def _deliver_batch(self) -> None:
        """Send the collected batch. Outages are retried until Odoo
        answers. An event Odoo keeps rejecting is isolated and dropped, or
        it would block every later event."""
        size = len(self._batch)
        rejections = 0
        while self._batch:
            chunk = self._batch[:size]
            try:
                await self.post("/3cx/webhook/events", chunk)
            except Exception as exc:
                if _is_rejected(exc):
                    rejections += 1
                    if rejections >= MAX_REJECTIONS:
                        rejections = 0
                        if len(chunk) > 1:
                            size = 1
                        else:
                            logger.error(
                                "Odoo rejected the %s event for %s %d times; "
                                "event dropped", chunk[0].get("event"),
                                chunk[0].get("entity"), MAX_REJECTIONS)
                            del self._batch[0]
                        continue
                logger.warning(
                    "Event batch POST failed (%s); retrying in %ss",
                    exc, SEND_FAIL_DELAY)
                await asyncio.sleep(SEND_FAIL_DELAY)
                continue
            logger.debug("Forwarded %d event(s) to Odoo", len(chunk))
            del self._batch[:len(chunk)]
            rejections = 0

    async def flush(self) -> None:
        """Send what is still queued, once the worker has stopped. A lost
        Remove would leave its call active in Odoo."""
        while not self._outbox.empty():
            self._batch.append(self._outbox.get_nowait())
        while self._batch:
            chunk = self._batch[:self.batch_size]
            await self.post("/3cx/webhook/events", chunk)
            del self._batch[:len(chunk)]

    def save_outbox(self, path: str) -> None:
        """Keep undelivered events for the next start. The registry no longer
        knows the participants whose Remove is among them."""
        events = self._batch + [
            self._outbox.get_nowait() for _ in range(self._outbox.qsize())]
        if not events:
            return
        try:
            write_private_json(path, {"events": events})
        except Exception as exc:
            logger.warning("Cannot write event outbox %s: %s", path, exc)

    def load_outbox(self, path: str) -> None:
        """Queue the events an earlier run could not deliver. Odoo ignores
        those it has already processed."""
        file = Path(path)
        if not file.is_file():
            return
        try:
            events = json.loads(file.read_text())["events"]
            file.unlink()
        except Exception as exc:
            logger.warning("Cannot read event outbox %s: %s", path, exc)
            return
        for event in events:
            self.enqueue_event(event)
