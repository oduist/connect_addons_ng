"""Recording upload pipeline.

MixMonitor writes files on the Asterisk host; the agent runs next to it
with the monitor directory mounted. After a channel with a known
``MIXMONITOR_FILENAME`` hangs up, the uploader waits for the file to
stabilize (MixMonitor finalizes asynchronously), then PUTs it to
``/asterisk/webhook/recording/<uniqueid>.<ext>``. Pending uploads are
persisted to the state file so a restart doesn't lose them.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path

from .odoo_client import OdooClient

logger = logging.getLogger(__name__)

RETRY_DELAY_START = 5.0
RETRY_DELAY_MAX = 600.0
STABLE_POLL_DELAY = 2.0
STABLE_POLL_TRIES = 10


class RecordingUploader:
    def __init__(
        self,
        odoo: OdooClient,
        state_path: str,
        upload_delay: float = 5.0,
        max_mb: int = 200,
        retry_hours: int = 24,
        delete_after_upload: bool = False,
        enabled: bool = True,
        managed: bool = False,
        retention_days: int = 0,
    ):
        self.odoo = odoo
        self.managed = managed
        self.retention_days = retention_days if managed else 0
        self.state_path = state_path
        self.upload_delay = upload_delay
        self.max_bytes = max_mb * 1024 * 1024
        self.retry_seconds = retry_hours * 3600
        self.delete_after_upload = delete_after_upload
        self._enabled = asyncio.Event()
        self.set_enabled(enabled)
        self._queue: asyncio.Queue[tuple[str, str, float, float]] = asyncio.Queue()
        self._pending: dict[str, str] = {}  # uniqueid -> path
        self.uploaded_count = 0
        self.failed_count = 0
        self._load_pending()

    # ------------------------------------------------------------------
    # Persistence of pending uploads
    # ------------------------------------------------------------------

    def _load_pending(self) -> None:
        path = Path(self.state_path)
        if not path.is_file():
            return
        try:
            state = json.loads(path.read_text())
            for uniqueid, file_path in state.get(
                    "pending_recordings", {}).items():
                self.schedule(uniqueid, file_path, persist=False)
            if self._pending:
                logger.info("Restored %d pending recording upload(s)",
                            len(self._pending))
        except Exception as exc:
            logger.warning("Cannot read state file %s: %s",
                           self.state_path, exc)

    def _save_pending(self) -> None:
        path = Path(self.state_path)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            state = {}
            if path.is_file():
                try:
                    state = json.loads(path.read_text())
                except Exception:
                    state = {}
            state["pending_recordings"] = dict(self._pending)
            temporary = path.with_suffix(".pending.tmp")
            temporary.write_text(json.dumps(state, indent=2, sort_keys=True))
            temporary.replace(path)
        except Exception as exc:
            logger.warning("Cannot write state file %s: %s",
                           self.state_path, exc)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @property
    def enabled(self) -> bool:
        return self._enabled.is_set()

    def set_enabled(self, enabled: bool) -> None:
        if enabled:
            self._enabled.set()
        else:
            self._enabled.clear()

    def schedule(self, uniqueid: str, file_path: str,
                 persist: bool = True) -> None:
        # Managed files are created only by the published dialplan. A cold
        # start without Odoo must still persist them until uploads resume.
        if (persist and not self.enabled and not self.managed) or uniqueid in self._pending:
            return
        self._pending[uniqueid] = file_path
        self._queue.put_nowait((uniqueid, file_path, time.time(), RETRY_DELAY_START))
        if persist:
            self._save_pending()

    def pending_count(self) -> int:
        return len(self._pending)

    # ------------------------------------------------------------------
    # Worker
    # ------------------------------------------------------------------

    async def _wait_stable(self, path: str) -> bool:
        """Wait until the file stops growing (MixMonitor finished)."""
        last_size = -1
        for _ in range(STABLE_POLL_TRIES):
            try:
                size = os.path.getsize(path)
            except OSError:
                return False
            if size == last_size and size > 0:
                return True
            last_size = size
            await asyncio.sleep(STABLE_POLL_DELAY)
        return False

    async def _upload(self, uniqueid: str, path: str) -> bool:
        if not os.path.isfile(path) or not await self._wait_stable(path):
            raise OSError("Recording is missing or still being written")
        await self._enabled.wait()
        size = os.path.getsize(path)
        if self.managed and size <= 44 and path.endswith(".wav"):
            # MixMonitor with the bridge-only option creates a header on unanswered calls.
            if self.delete_after_upload:
                os.unlink(path)
            elif self.retention_days:
                # There is no audio to acknowledge. Expire the empty file too.
                self._mark_uploaded(Path(path))
            return False
        if size > self.max_bytes:
            logger.warning("Recording %s is %d bytes (limit %d); skipped",
                           uniqueid, size, self.max_bytes)
            return False
        ext = os.path.splitext(path)[1].lstrip(".") or "wav"
        with open(path, "rb") as fh:
            data = fh.read()
        await self.odoo.put_file(
            "/asterisk/webhook/recording/{}.{}".format(uniqueid, ext), data)
        logger.info("Uploaded recording %s (%d bytes)", uniqueid, size)
        if self.delete_after_upload:
            try:
                os.unlink(path)
            except OSError as exc:
                logger.warning("Cannot delete %s: %s", path, exc)
        elif self.retention_days:
            # Mark this version only after Odoo has acknowledged its audio.
            self._mark_uploaded(Path(path))
        return True

    @staticmethod
    def _mark_uploaded(path):
        stat = path.stat()
        path.with_suffix(".wav.uploaded").write_text(f"{stat.st_size}:{stat.st_mtime_ns}")

    def expire_uploaded(self, directory):
        if not self.retention_days:
            return
        before = time.time() - self.retention_days * 86400
        for marker in directory.glob("*.wav.uploaded"):
            try:
                if marker.is_symlink() or marker.stat().st_mtime >= before:
                    continue
                audio = marker.with_suffix("")
                if audio.is_symlink() or audio.stem in self._pending:
                    continue
                if audio.is_file():
                    stat = audio.stat()
                    if marker.read_text() != f"{stat.st_size}:{stat.st_mtime_ns}":
                        continue
                    audio.unlink()
                marker.unlink()
            except OSError as exc:
                logger.warning("Cannot expire %s: %s", marker, exc)

    async def retention_worker(self):
        while True:
            await asyncio.to_thread(self.expire_uploaded, Path("/var/spool/asterisk/monitor"))
            await asyncio.sleep(3600)

    async def worker(self) -> None:
        while True:
            uniqueid, path, queued_at, delay = await self._queue.get()
            await asyncio.sleep(max(0, queued_at + self.upload_delay - time.time()))
            await self._enabled.wait()
            try:
                if await self._upload(uniqueid, path):
                    self.uploaded_count += 1
                else:
                    self.failed_count += 1
            except Exception as exc:
                if time.time() - queued_at < self.retry_seconds:
                    logger.warning(
                        "Recording %s upload failed (%s); retry in %.0fs",
                        uniqueid, exc, delay)
                    retry = (uniqueid, path, queued_at, min(delay * 2, RETRY_DELAY_MAX))
                    asyncio.get_running_loop().call_later(
                        delay, self._queue.put_nowait, retry)
                    continue
                logger.error("Giving up on recording %s: %s", uniqueid, exc)
                self.failed_count += 1
            self._pending.pop(uniqueid, None)
            self._save_pending()
