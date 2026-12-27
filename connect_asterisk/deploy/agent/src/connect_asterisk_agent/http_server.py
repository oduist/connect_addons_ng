"""FastAPI app — the Odoo → agent direction.

Endpoints:
  POST /originate        — click-to-call AMI Originate
  POST /ami_action       — generic AMI action passthrough
  POST /recording_fetch  — re-upload a recording file
  POST /sync             — nudge the reconciler (config/channels)
  GET  /api/status       — version, AMI/Odoo health, counters
  GET  /healthz          — liveness (unauthenticated, always 200)
  GET  /asterisk/healthz — readiness (503 unless AMI is connected)

Everything except the health probes requires ``Authorization: Bearer
<agent_token>``. Managed PBX restricts actions to status and validated
phone originates. External PBXs use their AMI user's write classes.
"""
from __future__ import annotations

import logging
import json
import re
from pathlib import Path
import secrets
import time

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse

from . import __version__
from .ami import AMIClient
from .ami_handler import AMIHandler
from .call_state import CallState
from .config import AgentSettings
from .odoo_client import OdooClient
from .recordings import RecordingUploader
from .reconciler import Reconciler

logger = logging.getLogger(__name__)
MONITOR = Path("/var/spool/asterisk/monitor")


def _check_bearer(request: Request, token: str) -> bool:
    if not token:
        return False
    auth = request.headers.get("Authorization", "")
    if not auth.lower().startswith("bearer "):
        return False
    # Starlette decodes headers as latin-1. Text comparison is ASCII-only.
    return secrets.compare_digest(
        auth[7:].strip().encode("latin-1"), token.encode())


async def _json_object(request: Request) -> dict:
    payload = await request.json()
    if payload is not None and not isinstance(payload, dict):
        raise ValueError("Expected a JSON object")
    return payload or {}


def managed_action(action):
    if action == {"Action": "CoreStatus"}:
        return True
    if (action.get("Action") != "Originate" or action.get("Context") != "from-internal"
            or str(action.get("Priority")) != "1" or set(action) - {
                "Action", "Context", "Priority", "Timeout", "Channel", "Exten", "Async",
                "EarlyMedia", "CallerID", "ChannelId", "OtherChannelId", "Variable"}):
        return False
    if not (re.fullmatch(r"PJSIP/[A-Za-z0-9_.-]+", str(action.get("Channel")))
            and not action["Channel"].startswith("PJSIP/provider-")
            and all(not str(action.get(key, '')).startswith(('pbx-notice-', 'pbx-coach-'))
                    for key in ('ChannelId', 'OtherChannelId'))
            and re.fullmatch(r"[+]?[0-9]{1,20}", str(action.get("Exten")))):
        return False
    return all(re.fullmatch(r"__(REALCALLERIDNUM|CALLERIDNUMINTERNAL)=[0-9]+", str(v))
               for v in action.get("Variable", []))


def build_app(
    settings: AgentSettings,
    ami: AMIClient,
    odoo: OdooClient,
    handler: AMIHandler,
    call_state: CallState,
    recordings: RecordingUploader | None,
    reconciler: Reconciler,
    started_at: float,
) -> FastAPI:
    app = FastAPI(title="connect-asterisk-agent")

    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        if request.url.path in ("/healthz", "/asterisk/healthz"):
            return await call_next(request)
        if _check_bearer(request, settings.agent_token):
            return await call_next(request)
        return JSONResponse(
            {"error": "unauthorized"},
            status_code=status.HTTP_401_UNAUTHORIZED,
            headers={"WWW-Authenticate": "Bearer"},
        )

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    @app.get("/asterisk/healthz")
    async def readiness():
        if not ami.is_connected:
            return JSONResponse(
                {"status": "degraded", "ami_connected": False},
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return {"status": "ok", "ami_connected": True}

    @app.get("/api/status")
    async def api_status():
        return {
            "version": __version__,
            "ami_connected": ami.is_connected,
            "asterisk_banner": ami.asterisk_banner,
            "odoo_ok": odoo.last_call_ok,
            "uptime_seconds": int(time.time() - started_at),
            "outbox_depth": odoo.outbox_depth(),
            "events_forwarded": handler.forwarded_count,
            "events_dropped": handler.dropped_count,
            "recordings_pending": recordings.pending_count()
                                  if recordings else 0,
            "recordings_uploaded": recordings.uploaded_count
                                   if recordings else 0,
        }

    @app.post("/sync")
    async def sync_endpoint(request: Request):
        try:
            payload = await _json_object(request)
        except Exception:
            payload = {}
        scope = payload.get("scope", "all")
        if not isinstance(scope, str):
            return JSONResponse({"error": "bad_scope"}, status_code=400)
        reconciler.trigger(scope=scope)
        return {"status": "queued", "scope": scope}

    @app.post("/ami_action")
    async def ami_action(request: Request):
        try:
            payload = await _json_object(request)
        except Exception:
            return JSONResponse({"error": "bad_json"}, status_code=400)
        action = payload.get("action")
        if not isinstance(action, dict) or not action.get("Action"):
            return JSONResponse({"error": "bad_action"}, status_code=400)
        if settings.managed_pbx and not managed_action(action):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        collect = bool(payload.get("collect_events"))
        try:
            timeout = float(payload.get("timeout") or 10)
        except (TypeError, ValueError):
            return JSONResponse({"error": "bad_timeout"}, status_code=400)
        try:
            response = await ami.action(
                action, timeout=timeout, collect_events=collect)
        except Exception as exc:
            logger.warning("AMI action %s failed: %s",
                           action.get("Action"), exc)
            return JSONResponse({"error": str(exc)}, status_code=502)
        return {"response": response}

    @app.post("/api/supervision")
    async def supervision(request: Request):
        if not settings.managed_pbx:
            return JSONResponse({"error": "not_managed"}, status_code=404)
        from .pbx import HOME
        from .supervision import request_session
        try:
            data = await request.json()
            meta = json.loads((HOME / "stable" / "checks.json").read_text())
            if await request_session(ami, meta, data):
                return {"ok": True}
        except Exception as exc:
            logger.warning("Supervision unavailable (%s)", type(exc).__name__)
        return JSONResponse({"error": "ineligible_call"}, status_code=409)

    @app.post("/originate")
    async def originate(request: Request):
        # Originate is just an AMI action, but kept as a dedicated
        # endpoint so the API reads explicitly and can grow originate-
        # specific logic (e.g. pending-ChannelId bookkeeping) without
        # touching the generic passthrough.
        try:
            payload = await _json_object(request)
        except Exception:
            return JSONResponse({"error": "bad_json"}, status_code=400)
        action = payload.get("action")
        if not isinstance(action, dict) or \
                action.get("Action") != "Originate":
            return JSONResponse({"error": "bad_action"}, status_code=400)
        if settings.managed_pbx and not managed_action(action):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        try:
            response = await ami.action(action, timeout=15)
        except Exception as exc:
            logger.warning("Originate failed: %s", exc)
            return JSONResponse({"error": str(exc)}, status_code=502)
        return {"response": response}

    @app.post("/recording_fetch")
    async def recording_fetch(request: Request):
        if recordings is None or not recordings.enabled:
            return JSONResponse(
                {"error": "recordings_disabled"}, status_code=400)
        try:
            payload = await _json_object(request)
        except Exception:
            return JSONResponse({"error": "bad_json"}, status_code=400)
        uniqueid = payload.get("sid") or ""
        path = payload.get("path") or ""
        if not path:
            info = call_state.get(uniqueid)
            path = info.recording_path if info else ""
        if not uniqueid or not path:
            return JSONResponse({"error": "unknown_recording"},
                                status_code=404)
        if settings.managed_pbx and (not re.fullmatch(r"[a-zA-Z0-9.-]+", uniqueid)
                                     or Path(path).resolve() != MONITOR / (uniqueid + ".wav")):
            return JSONResponse({"error": "unknown_recording"}, status_code=404)
        recordings.schedule(uniqueid, path)
        return {"status": "queued", "sid": uniqueid, "path": path}

    return app
