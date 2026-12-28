"""Config pull + participant-state healing.

Two jobs, one debounced loop (the ADR-026 sidecar pattern):

* ``config`` scope — pull /3cx/api/config from Odoo, apply the PBX URL
  and the 3CX API client credentials, persist them to the JSON cache so
  the agent can boot without Odoo next time. A credential change
  invalidates the cached token.
* ``participants`` scope — GET the Call Control full-state dump and
  diff against the local registry: participants the agent tracks but
  the PBX no longer lists get a synthetic ``remove`` (heals events
  missed during WS downtime), so Odoo channels never stay active
  forever. New participants and those whose status changed are fetched
  again.

Triggered on WS reconnect, on /sync from Odoo, and on a periodic
safety-net interval.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Awaitable, Callable

from .config import (
    AgentSettings,
    runtime_cache_keys,
    runtime_cache_path,
    save_runtime_cache,
)
from .handler import CallControlHandler, EVENT_UPSERT
from .odoo_client import OdooClient
from .state import ParticipantRegistry, same_call
from .tcx_api import ThreeCXClient

logger = logging.getLogger(__name__)

DEBOUNCE_DELAY = 1.0


def live_participants(state_dump) -> dict[str, dict]:
    """Map entity paths to participants from the /callcontrol dump.

    The dump shape is only partially documented; parse defensively:
    a list of DN objects, each carrying its number under ``dn`` (or
    ``number``) and a ``participants`` list of objects with ``id``.
    """
    entities: dict[str, dict] = {}
    if not isinstance(state_dump, list):
        return entities
    for item in state_dump:
        if not isinstance(item, dict):
            continue
        dn = item.get("dn") or item.get("number") or ""
        for participant in item.get("participants") or []:
            if not isinstance(participant, dict):
                continue
            pid = participant.get("id")
            if dn and pid is not None:
                entities["/callcontrol/{}/participants/{}".format(
                    dn, pid)] = participant
    return entities


def live_participant_entities(state_dump) -> set[str]:
    """Extract participant entity paths from the /callcontrol dump."""
    return set(live_participants(state_dump))


class Reconciler:
    def __init__(
        self,
        settings: AgentSettings,
        odoo: OdooClient,
        tcx: ThreeCXClient,
        handler: CallControlHandler,
        registry: ParticipantRegistry,
    ):
        self.settings = settings
        self.odoo = odoo
        self.tcx = tcx
        self.handler = handler
        self.registry = registry
        self.on_pbx_change: Callable[[], Awaitable[None]] | None = None
        self._wakeup = asyncio.Event()
        self._scopes: set[str] = set()

    def trigger(self, scope: str = "all") -> None:
        self._scopes.add(scope)
        self._wakeup.set()

    # ------------------------------------------------------------------
    # Scopes
    # ------------------------------------------------------------------

    async def _pull_config(self) -> None:
        config = await self.odoo.get("/3cx/api/config")
        if not isinstance(config, dict):
            return
        creds_changed = False
        for key in ("pbx_url", "client_id", "client_secret"):
            value = config.get(key)
            if value and value != getattr(self.settings, key):
                setattr(self.settings, key, value)
                creds_changed = True
        if "recordings_enabled" in config:
            self.settings.recordings_enabled = bool(
                config["recordings_enabled"])
        if creds_changed:
            self.tcx.invalidate_token()
            logger.info("3CX credentials updated from Odoo config")
        # Cache only what Odoo supplied. A cached env value would override
        # the env var after the admin changes it.
        cache = {key: config[key] for key in runtime_cache_keys()
                 if config.get(key) not in (None, "")}
        save_runtime_cache(
            runtime_cache_path(self.settings.state_path), cache)
        if creds_changed and self.on_pbx_change is not None:
            await self.on_pbx_change()

    async def _reconcile_participants(self) -> None:
        if not self.tcx.configured():
            return
        tracked = self.registry.active_entities()
        dump = await self.tcx.callcontrol_state()
        if not isinstance(dump, list):
            return
        live = live_participants(dump)
        for entity, participant in live.items():
            info = self.registry.get(entity)
            status = participant.get("status")
            # A changed status means its Upsert was missed; without it an
            # answered call would end as unanswered. An entry restored from
            # disk is sent again: its events may not have reached Odoo.
            if info is not None and info.last_seen is None \
                    and same_call(info.state, participant) and (
                        not status or status == info.state.get("status")):
                info.confirmed_at = time.time()
                continue
            await self.handler.handle_message({
                "event": {"event_type": EVENT_UPSERT, "entity": entity},
            })
        # The WS may have removed some of them since the snapshot.
        stale = (tracked - set(live)) & self.registry.active_entities()
        for entity in stale:
            logger.info("Reconcile: synthetic remove for %s", entity)
            self.handler.emit_synthetic_remove(entity)
        evicted = self.registry.evict_stale(set(live))
        if evicted:
            logger.debug("Evicted %d stale participant(s)", evicted)

    # ------------------------------------------------------------------
    # Loop
    # ------------------------------------------------------------------

    async def run_once(self, scopes: set[str]) -> None:
        if scopes & {"config", "all"}:
            try:
                await self._pull_config()
            except Exception as exc:
                logger.warning("Config pull failed: %s", exc)
        if scopes & {"participants", "all"}:
            try:
                await self._reconcile_participants()
            except Exception as exc:
                logger.warning("Participant reconcile failed: %s", exc)
            self.registry.save()

    async def run(self) -> None:
        # Initial config pull so the agent picks up credentials on boot.
        self.trigger("all")
        while True:
            try:
                await asyncio.wait_for(
                    self._wakeup.wait(),
                    timeout=max(15, self.settings.reconcile_interval))
            except asyncio.TimeoutError:
                self._scopes.add("all")
            await asyncio.sleep(DEBOUNCE_DELAY)
            scopes, self._scopes = self._scopes or {"all"}, set()
            self._wakeup.clear()
            await self.run_once(scopes)
