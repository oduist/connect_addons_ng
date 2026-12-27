"""AMI event pipeline: filter → trim → stamp → enqueue.

No business logic here — direction, status mapping and user matching
live in Odoo. The handler keeps only the mechanical filters (allowlist,
guard conditions), trims events to the forwarded field set, stamps
``EventTime`` with the agent clock (Asterisk events carry no usable
timestamp by default) and feeds the recording uploader.
"""
from __future__ import annotations

import logging
import re
import time

from .call_state import CallState
from .constants import DEFAULT_EVENTS, FORWARDED_FIELDS, event_passes
from .supervision import session_event
from .announcement import delivery_event
from .odoo_client import OdooClient
from .recordings import RecordingUploader
from .trace import CallLogs, VARIABLES, technical_event

logger = logging.getLogger(__name__)


class AMIHandler:
    def __init__(
        self,
        odoo: OdooClient,
        call_state: CallState,
        recordings: RecordingUploader | None,
        events: tuple[str, ...] = DEFAULT_EVENTS,
        trace: bool = False,
        managed: bool = False,
    ):
        self.odoo = odoo
        self.call_state = call_state
        self.recordings = recordings
        self.allowed = set(events)
        self.trace = trace
        self.managed = managed
        if managed:
            self.allowed.add("NewCallerid")
            self.logs = CallLogs()
        self.forwarded_count = 0
        self.dropped_count = 0

    def set_events(self, events: list[str]) -> None:
        if events:
            self.allowed = set(events)

    def handle(self, event: dict) -> None:
        name = event.get("Event", "")
        if event.get("_reconciled") and not self.call_state.get(event.get("Uniqueid")):
            # A real Hangup already closed the channel ahead of the snapshot.
            return
        if self.managed:
            audit = session_event(event)
            if audit is None:
                audit = delivery_event(event)
            if audit is not None:
                if audit:
                    self.odoo.enqueue_event(audit)
                    self.forwarded_count += 1
                return
        if self.managed and name == "ContactStatus":
            # Never include the contact URI, user agent or address in history.
            peer = event.get("AOR", "")
            status = event.get("ContactStatus", "")
            if (not peer.startswith("provider-") and
                    re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}", peer) and
                    status in {"Reachable", "NonQualified", "Unreachable", "Removed"}):
                self.odoo.enqueue_event({"Event": name, "AOR": peer, "ContactStatus": status,
                                         "EventTime": time.time()})
                self.forwarded_count += 1
            return
        if self.managed and (name == "Newexten" or
                             (name == "VarSet" and event.get("Variable") in VARIABLES)):
            normalized = self.call_state.normalize_local(event)
            detail = technical_event(normalized) if normalized else None
            if detail and detail.get("Uniqueid"):
                if detail.get("Variable") == "PBX_LOGID":
                    self.logs.link(detail)
                self.odoo.enqueue_event(detail)
                self.forwarded_count += 1
            return
        if self.trace and not self.managed:
            logger.debug("AMI recv: %s", event)
        if name not in self.allowed or not event_passes(event, managed=self.managed):
            self.dropped_count += 1
            return
        if self.managed:
            event = self.call_state.normalize_local(event)
            if event is None:
                self.dropped_count += 1
                return
        self.call_state.on_event(event)
        trimmed = {key: event[key] for key in FORWARDED_FIELDS
                   if key in event}
        if self.managed and type(event.get("_pbx_revision")) is int:
            trimmed["PBXRevision"] = event["_pbx_revision"]
        if self.managed and name == "Hangup":
            info = self.call_state.get(event.get("Uniqueid"))
            if info and info.interrupted:
                trimmed["PBXInterrupted"] = True
        trimmed["EventTime"] = time.time()
        try:
            self.odoo.enqueue_event(trimmed)
            self.forwarded_count += 1
        finally:
            # A full disk can reject the event. Still upload the recording.
            if name == "Hangup":
                uniqueid = event.get("Uniqueid", "")
                path = self.call_state.pop_recording(uniqueid)
                if path and self.recordings is not None:
                    self.recordings.schedule(uniqueid, path)
                self.call_state.forget(uniqueid)
