"""In-memory participant registry.

Tracks live Call Control participants by entity path so the agent can:
  * emit the last-known state with Remove events (the WS Remove payload
    only names the entity — 3CX no longer serves it);
  * stamp the answer time when a participant turns Connected;
  * diff against the PBX full-state dump (reconciliation).

The registry is intentionally tiny — no business state, TTL-evicted to
bound memory if Remove events are ever missed. It is saved next to the
state file: after a restart the reconciler still has to end the calls that
finished while the agent was down.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .config import write_private_json

logger = logging.getLogger(__name__)


def same_call(first: dict, second: dict) -> bool:
    """False when both states name a call leg and the legs differ. The PBX
    can give a participant id to another call."""
    for key in ("callid", "legid"):
        a, b = first.get(key), second.get(key)
        if a not in (None, "") and b not in (None, "") and str(a) != str(b):
            return False
    return True


@dataclass
class ParticipantInfo:
    entity: str
    dn: str = ""
    participant_id: str = ""
    state: dict = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    answered_at: float | None = None
    # Set only on entries loaded from disk that the PBX has not confirmed.
    last_seen: float | None = None
    # When the participant was last known to be on the PBX.
    confirmed_at: float = field(default_factory=time.time)


class ParticipantRegistry:
    def __init__(self, ttl: int = 21600, path: str = ""):
        self.ttl = ttl
        self.path = path
        self._participants: dict[str, ParticipantInfo] = {}

    def load(self) -> None:
        """Restore the participants tracked before a restart."""
        if not self.path or not Path(self.path).is_file():
            return
        try:
            data = json.loads(Path(self.path).read_text())
            restored = [ParticipantInfo(**entry)
                        for entry in data["participants"]]
        except Exception as exc:
            logger.warning("Cannot read participants %s: %s", self.path, exc)
            return
        self._participants = {info.entity: info for info in restored}

    def save(self) -> None:
        if not self.path:
            return
        now = time.time()
        try:
            write_private_json(self.path, {"participants": [
                dict(asdict(info), last_seen=info.last_seen or now)
                for info in self._participants.values()]})
        except Exception as exc:
            logger.warning("Cannot write participants %s: %s", self.path, exc)

    def on_upsert(self, entity: str, dn: str, participant_id: str,
                  state: dict) -> ParticipantInfo:
        info = self._participants.get(entity)
        if info is None:
            info = ParticipantInfo(
                entity=entity, dn=dn, participant_id=participant_id)
            self._participants[entity] = info
        info.state = state or {}
        info.last_seen = None
        if info.answered_at is None and \
                (state or {}).get("status") == "Connected":
            info.answered_at = time.time()
        info.confirmed_at = time.time()
        return info

    def confirm_all(self) -> None:
        """The WebSocket was open until now and reported no Remove."""
        now = time.time()
        for info in self._participants.values():
            info.confirmed_at = now

    def pop(self, entity: str) -> ParticipantInfo | None:
        return self._participants.pop(entity, None)

    def get(self, entity: str) -> ParticipantInfo | None:
        return self._participants.get(entity)

    def active_entities(self) -> set[str]:
        return set(self._participants)

    def evict_stale(self, live: set[str] = frozenset()) -> int:
        """Drop TTL-expired entries the PBX no longer lists; return how
        many. A live entry must stay: its Remove needs the call ids."""
        now = time.time()
        stale = [
            entity for entity, info in self._participants.items()
            if entity not in live and now - info.created_at > self.ttl
        ]
        for entity in stale:
            del self._participants[entity]
        return len(stale)
