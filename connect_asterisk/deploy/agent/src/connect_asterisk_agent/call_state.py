"""Channel registry with restart recovery for active channels.

Tracks live channels by Uniqueid so the agent can:
  * remember MixMonitor recording paths announced via VarSet;
  * know which channels Odoo believes are alive (reconciliation diff);
  * remember pending click-to-call ChannelIds.

The registry is intentionally tiny — no business state, TTL-evicted to
bound memory if Hangup events are ever missed.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass
class ChannelInfo:
    uniqueid: str
    channel: str = ""
    created_at: float = field(default_factory=time.time)
    recording_path: str = ""
    scoped: bool = False
    stop_pending: bool = False
    stop_acknowledged: bool = False
    withhold_recording: bool = False
    interrupted: bool = False
    hung_up: bool = False
    local_control: str = ""
    local_root: str = ""


class CallState:
    def __init__(self, ttl: int = 21600, path: Path | None = None):
        self.ttl = ttl
        self.path = path
        self._channels: dict[str, ChannelInfo] = {}
        if path and path.is_file():
            try:
                self._channels = {
                    uid: ChannelInfo(**data)
                    for uid, data in json.loads(path.read_text()).items()
                }
            except (OSError, ValueError, TypeError, AttributeError):
                logger.exception("Could not restore active channels")
        self._local_roots = {info.local_control: uid for uid, info in self._channels.items()
                             if info.local_control}

    def _save(self) -> None:
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps({
                uid: asdict(info) for uid, info in self._channels.items()
                if not info.hung_up
            }))
            temporary.replace(self.path)
        except OSError:
            logger.exception("Could not persist active channels")

    def on_event(self, event: dict) -> None:
        name = event.get("Event")
        uniqueid = event.get("Uniqueid", "")
        if not uniqueid:
            return
        if name == "Newchannel":
            info = self._channels.setdefault(uniqueid, ChannelInfo(uniqueid))
            info.channel = event.get("Channel") or info.channel
            self._save()
        elif name == "VarSet" and \
                event.get("Variable") == "MIXMONITOR_FILENAME":
            info = self._channels.setdefault(
                uniqueid, ChannelInfo(uniqueid=uniqueid,
                                      channel=event.get("Channel", "")))
            info.recording_path = event.get("Value", "")
            self._save()
        elif name == "Hangup":
            info = self._channels.get(uniqueid)
            if info is not None:
                if event.get("_reconciled") and info.scoped:
                    info.withhold_recording = True
                info.hung_up = True

    def scoped_recording(self, event: dict) -> str:
        """Track an answering leg and return the channel awaiting StopMixMonitor."""
        sid = event.get("Uniqueid")
        name = event.get("Event")
        if not sid:
            return ""
        if (name == "VarSet" and event.get("Variable") == "PBX_SCOPED_RECORD"
                and event.get("Value") == "1"):
            info = self._channels.setdefault(sid, ChannelInfo(sid, channel=event.get("Channel", "")))
            info.scoped = True
            self._save()
            return ""
        info = self._channels.get(sid)
        if not info or not info.scoped:
            return ""
        if name == "MixMonitorStop":
            self.stopped(sid)
            return ""
        if name != "BridgeLeave" and not (name == "BridgeEnter" and info.stop_pending):
            return ""
        if info.stop_pending or not info.channel or event.get("Channel") != info.channel:
            # A second bridge can already contain a participant who opted out.
            info.withhold_recording = True
        info.stop_pending = True
        self._save()
        return info.channel if not info.stop_acknowledged and event.get("Channel") == info.channel else ""

    def acknowledge_stop(self, sid: str) -> None:
        # AMI action replies bypass the event queue. A new BridgeEnter can
        # already be queued ahead of MixMonitorStop when Success arrives.
        info = self._channels.get(sid)
        if info and info.stop_pending:
            info.stop_acknowledged = True
            self._save()

    def lost_event(self, event: dict) -> None:
        """A saturated FIFO cannot prove where a selective recording ended."""
        sid = event.get("Uniqueid")
        name = event.get("Event")
        if (event.get("_session_start") is True or name in ("Newchannel", "Pickup", "Hangup")
                or (name == "Newstate" and event.get("ChannelStateDesc") == "Up")):
            self.interrupt_recordings()
        if not sid:
            return
        if name == "VarSet" and event.get("Variable") == "PBX_SCOPED_RECORD" and event.get("Value") == "1":
            # The flag itself may be evicted before the consumer sees it.
            self.scoped_recording(event)
        elif name not in ("BridgeLeave", "BridgeEnter", "MixMonitorStop"):
            return
        info = self._channels.get(sid)
        if info and info.scoped and not info.withhold_recording:
            info.withhold_recording = True
            self._save()
            logger.warning("Lost AMI recording boundary for %s", sid)

    def interrupt_recordings(self) -> None:
        """A missing interval in the AMI stream can hide an entire transfer."""
        changed = False
        for info in self._channels.values():
            if not info.interrupted:
                info.interrupted = True
                changed = True
            if info.scoped:
                changed |= not info.withhold_recording
                info.withhold_recording = True
        if changed:
            self._save()

    def stopped(self, sid: str) -> None:
        info = self._channels.get(sid)
        if info:
            info.scoped = info.stop_pending = info.stop_acknowledged = False
            self._save()

    def pop_recording(self, uniqueid: str) -> str:
        """Return and clear the recording path of a hung-up channel."""
        info = self._channels.get(uniqueid)
        if info is None or not info.recording_path:
            return ""
        if (info.stop_pending and not info.stop_acknowledged) or info.withhold_recording:
            logger.warning("Withholding local recording %s: unconfirmed bridge boundary", uniqueid)
            return ""
        path, info.recording_path = info.recording_path, ""
        return path

    def forget(self, uniqueid: str) -> None:
        info = self._channels.pop(uniqueid, None)
        if info is not None:
            if info.local_control:
                self._local_roots.pop(info.local_control, None)
            self._save()

    def active_uniqueids(self) -> set[str]:
        return {uid for uid, info in self._channels.items()
                if not info.hung_up}

    def get(self, uniqueid: str) -> ChannelInfo | None:
        return self._channels.get(uniqueid)

    def normalize_local(self, event: dict) -> dict | None:
        """Use the Local dialplan half's real ID for its entire call tree."""
        channel = event.get("Channel", "")
        uid = event.get("Uniqueid", "")
        linked = event.get("Linkedid", "")
        name = event["Event"]
        if channel.startswith("Local/"):
            if not uid:
                return None
            if channel.endswith(";1"):
                # Only a self-linked control leg starts a new call. A queue
                # can create other Local pairs with the same linked ID.
                if name == "Newchannel" and uid == linked and uid not in self._local_roots:
                    self.on_event(event)
                elif name == "Hangup":
                    self.forget(uid)
                return None
            if not channel.endswith(";2"):
                return None
            if name == "Newchannel":
                root = self.get(linked)
                if not root or root.channel != channel[:-1] + "1":
                    return None
                # Persist the alias on the actual recording owner. The control
                # leg can hang up before the trunk and the dialplan leg.
                self._channels.pop(linked)
                self._channels[uid] = ChannelInfo(uid, channel, local_control=linked)
                self._local_roots[linked] = uid
            elif not self.get(uid):
                return None
            return dict(event, Linkedid=uid)
        # Asterisk can hang up the dialplan leg before the SIP channel.
        # Keep the association on the child until its own final event.
        if name == "Newchannel" and uid and linked in self._local_roots:
            info = self._channels.setdefault(uid, ChannelInfo(uid))
            info.local_root = self._local_roots[linked]
        info = self.get(uid)
        if info and info.local_root:
            return dict(event, Linkedid=info.local_root)
        return event

    def evict_stale(self, *, alive=()) -> int:
        """Never age out a call that Asterisk just confirmed is live."""
        now = time.time()
        stale = [
            uid for uid, info in self._channels.items()
            if (info.hung_up and not info.recording_path)
            or (uid not in alive and now - info.created_at > self.ttl)
        ]
        for uid in stale:
            info = self._channels.pop(uid)
            if info.local_control:
                self._local_roots.pop(info.local_control, None)
        if stale:
            self._save()
        return len(stale)
