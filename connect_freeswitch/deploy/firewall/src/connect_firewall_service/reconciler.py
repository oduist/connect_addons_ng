"""Reconciler — pulls desired state from Odoo and applies it to ipsets.

Triggered by:
  * the HTTP endpoint ``/firewall/sync`` (Odoo postcommit hook);
  * its own internal timer every ``RECONCILE_INTERVAL`` seconds (safety
    net for missed POSTs).

A short debounce window collapses bursts of POSTs into a single Odoo
fetch.
"""
from __future__ import annotations

import asyncio
import logging
import time

from . import ipset_manager, iptables_manager
from .config import (
    ServiceSettings,
    runtime_cache_keys,
    save_runtime_cache,
)
from .constants import (
    IPSET_AUTHENTICATED,
    IPSET_BANNED,
    IPSET_BLACKLIST,
    IPSET_EXPIRE_LONG,
    IPSET_EXPIRE_SHORT,
    IPSET_WHITELIST,
    IPV6_SET_SUFFIX,
)
from .net_utils import normalize_entry
from .odoo_client import OdooClient

logger = logging.getLogger(__name__)

DEBOUNCE_SECONDS = 1.0
RECONCILE_INTERVAL = 300.0  # 5 minutes safety net
STARTUP_RETRY_INTERVAL = 30.0  # until the first successful sync


def _format_comment(record: dict) -> str:
    """Build the ipset comment shown in the dashboard from a whitelist /
    blacklist record fetched from Odoo (uses ``name`` plus optional
    ``note``)."""
    parts = [str(record.get("name") or "").strip()]
    note = str(record.get("note") or "").strip()
    if note:
        parts.append(note)
    # ipset comments cap at 255 chars; ipset rejects newlines.
    text = " — ".join(p for p in parts if p)
    return text.replace("\n", " ")[:255]


def _split_by_family(rows: list) -> tuple[list, list]:
    """Turn Odoo whitelist/blacklist rows into per-family (entry, comment)
    pairs, normalized to ipset's canonical spelling. Rows that don't
    parse as an IP or CIDR are skipped with a warning."""
    v4, v6 = [], []
    for record in rows:
        raw = record.get("ip_or_cidr")
        try:
            entry, version = normalize_entry(raw)
        except (TypeError, ValueError):
            logger.warning("Skipping invalid list entry from Odoo: %r", raw)
            continue
        (v4 if version == 4 else v6).append((entry, _format_comment(record)))
    return v4, v6


def _sync_list(base_set: str, rows: list) -> tuple[int, int]:
    """Reconcile both family sets of a whitelist/blacklist pair."""
    added = removed = 0
    errors = []
    for suffix, entries in zip(("", IPV6_SET_SUFFIX), _split_by_family(rows)):
        try:
            a, r = ipset_manager.replace_contents(base_set + suffix, entries)
        except RuntimeError as exc:
            # A refused entry must not stop the other family.
            errors.append(str(exc))
        else:
            added += a
            removed += r
    if errors:
        raise RuntimeError("; ".join(errors))
    return added, removed


def _install_baseline(settings: ServiceSettings) -> None:
    # Every set exists per address family: base name = IPv4 (inet),
    # "6"-suffixed twin = IPv6 (inet6).
    for family, suffix in (("inet", ""), ("inet6", IPV6_SET_SUFFIX)):
        ipset_manager.ensure_set(
            IPSET_WHITELIST + suffix, family=family, set_type="hash:net",
        )
        ipset_manager.ensure_set(
            IPSET_BLACKLIST + suffix, family=family, set_type="hash:net",
        )
        ipset_manager.ensure_set(
            IPSET_AUTHENTICATED + suffix, family=family,
            timeout=settings.firewall_authenticated_timeout,
        )
        ipset_manager.ensure_set(
            IPSET_BANNED + suffix, family=family,
            timeout=settings.firewall_banned_timeout,
        )
        ipset_manager.ensure_set(
            IPSET_EXPIRE_SHORT + suffix, family=family,
            timeout=settings.firewall_expire_short_timeout,
        )
        ipset_manager.ensure_set(
            IPSET_EXPIRE_LONG + suffix, family=family,
            timeout=settings.firewall_expire_long_timeout,
        )
    iptables_manager.apply_baseline(
        settings.firewall_tcp_ports, settings.firewall_udp_ports,
    )


class Reconciler:
    def __init__(self, settings: ServiceSettings, odoo: OdooClient):
        self.settings = settings
        self.odoo = odoo
        self._event = asyncio.Event()
        self._pending_scope = "all"
        self._applied: tuple[bool, str, str] | None = None
        self.last_sync_at: float | None = None
        self.last_sync_scope: str | None = None
        self.last_sync_error: str | None = None

    def trigger(self, scope: str = "all") -> None:
        """Wake the reconciler to sync the given scope soon."""
        if self._event.is_set() and self._pending_scope != scope:
            scope = "all"
        self._pending_scope = scope
        self._event.set()

    def apply_baseline(self) -> None:
        """Apply changes once. Retry a failed kernel update on the next sync.

        Rules are also reinstalled when another tool flushed our hooks.
        """
        enabled = self.settings.firewall_enabled
        desired = (enabled, self.settings.firewall_tcp_ports, self.settings.firewall_udp_ports)
        if self._applied == desired and (
            not enabled or iptables_manager.hooks_installed(*desired[1:])
        ):
            return
        # If any command fails, the last known state may now be partial.
        # A retry must also work if the operator restores the old values.
        self._applied = None
        if enabled:
            _install_baseline(self.settings)
        else:
            iptables_manager.teardown()
        self._applied = desired

    async def _apply_settings(self, cfg: dict) -> None:
        changed = False
        for key in runtime_cache_keys():
            if key not in cfg or cfg[key] is None:
                continue
            value = cfg[key]
            current = getattr(self.settings, key, None)
            # Odoo serializes a cleared Char field as false.
            if key in ("firewall_tcp_ports", "firewall_udp_ports"):
                value = ",".join(
                    port.strip() for port in str(value or "").split(",") if port.strip()
                )
            elif isinstance(current, bool):
                value = bool(value)
            elif isinstance(current, int):
                try:
                    value = int(value)
                except (TypeError, ValueError):
                    continue
                if key.endswith("_timeout"):
                    # ipset treats 0 as "never expires" and refuses values
                    # above its maximum, which would silently disable bans.
                    if value <= 0:
                        logger.warning("Ignoring %s=%s; keeping %s", key, value, current)
                        continue
                    value = min(value, ipset_manager.MAX_TIMEOUT)
            if value != current:
                setattr(self.settings, key, value)
                changed = True
        # Cache the first authoritative response even if every field is
        # at its default, so an explicit disable survives an offline restart.
        if changed or self._applied is None:
            save_runtime_cache(
                self.settings.config_cache_path,
                {k: getattr(self.settings, k) for k in runtime_cache_keys()},
            )

    async def _sync_once(self, scope: str) -> None:
        baseline_error = None
        if scope in ("all", "settings"):
            cfg = await self.odoo.get("/config")
            if not isinstance(cfg, dict) or "firewall_enabled" not in cfg:
                # Accepting it would report a sync that applied no settings.
                raise ValueError("Odoo returned no firewall settings")
            was_enabled = self._applied and self._applied[0]
            await self._apply_settings(cfg)
            try:
                self.apply_baseline()
            except Exception as exc:
                # A bad port list must not stop whitelist and blacklist
                # updates. Re-raised below so the failure is reported.
                logger.warning("Could not apply firewall rules: %s", exc)
                baseline_error = exc
            if not was_enabled and self.settings.firewall_enabled:
                # Lists may have changed while filtering was disabled.
                scope = "all"
        if self.settings.firewall_enabled:
            await self._sync_lists(scope)
        if baseline_error is not None:
            raise baseline_error

    async def _get_list(self, path: str) -> list:
        rows = await self.odoo.get(path)
        if not isinstance(rows, list):
            # Treating a malformed reply as empty would wipe the live set.
            raise ValueError("Odoo returned no list for {}".format(path))
        return rows

    async def _sync_lists(self, scope: str) -> None:
        errors = []
        for name, base_set in (
            ("whitelist", IPSET_WHITELIST), ("blacklist", IPSET_BLACKLIST),
        ):
            if scope not in ("all", name):
                continue
            rows = await self._get_list("/" + name)
            try:
                added, removed = _sync_list(base_set, rows)
            except RuntimeError as exc:
                # Still apply the other list; reported to the caller below.
                errors.append(str(exc))
            else:
                logger.info("%s sync: +%s -%s", name, added, removed)
        if errors:
            raise RuntimeError("; ".join(errors))

    async def run(self) -> None:
        """Reconciler main loop — periodic + on-demand syncs."""
        while True:
            try:
                interval = (
                    STARTUP_RETRY_INTERVAL if self.last_sync_at is None
                    else RECONCILE_INTERVAL
                )
                await asyncio.wait_for(self._event.wait(), timeout=interval)
                scope = self._pending_scope
                self._event.clear()
                # Debounce bursts.
                await asyncio.sleep(DEBOUNCE_SECONDS)
                # If more triggers arrived during the debounce, fold them in.
                if self._event.is_set():
                    # Any mix of scopes upgrades to "all" — it's cheap and
                    # avoids the bug where two different scopes inside the
                    # debounce window would silently keep only the first.
                    if scope != self._pending_scope:
                        scope = "all"
                    self._event.clear()
            except asyncio.TimeoutError:
                scope = "all"
            if self.last_sync_at is None or self.last_sync_error:
                # A narrow sync must not hide or delay an earlier failure.
                scope = "all"
            try:
                await self._sync_once(scope)
                self.last_sync_at = time.time()
                self.last_sync_scope = scope
                self.last_sync_error = None
                logger.debug("Reconciler sync done (scope=%s)", scope)
            except Exception as exc:
                self.last_sync_error = str(exc)
                logger.warning("Reconciler sync failed: %s", exc)
