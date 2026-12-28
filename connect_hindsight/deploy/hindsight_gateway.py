#!/usr/bin/env python3
"""Oduist Connect Hindsight gateway.

Pulls engine-neutral events from the Odoo `connect_hindsight` module (table connect.hindsight.outbox),
loads them into Hindsight (retain), and answers connect.hindsight.inbox requests via
Hindsight reflect. Odoo never calls out — this service PULLS over HTTP.

Engine-specific projection (ADR-011): one neutral Odoo event ->
  retain item { content, document_id, context, timestamp }
into the per-customer bank `<BANK_PREFIX><commercial_partner_id>` (ADR-003).

Config via environment variables:
  ODOO_BASE_URL      e.g. https://your-odoo.example.com
  ODOO_TOKEN         must equal Odoo Connect setting `memory_service_token`
  HINDSIGHT_BASE     default https://api.hindsight.vectorize.io
  HINDSIGHT_KEY      Hindsight API key (hsk_...)
  HINDSIGHT_TENANT   default "default"
  BANK_PREFIX        default "partner-"
  POLL_INTERVAL      seconds between cycles, default 5
  BATCH              outbox batch size, default 50
  RECALL_PORT        port of the /recall endpoint, default 8790
  RECALL_BUDGET      seconds shared by all banks of one recall, default 8

Run a single cycle:   python hindsight_gateway.py --once
Run the poll loop:     python hindsight_gateway.py
"""
import json
import logging
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests
from requests import exceptions as request_errors

log = logging.getLogger("hindsight-gateway")

# The engine is down, throttling us, out of credit or rejecting our key.
# Timeouts (504) are left out: one oversized event would block the queue.
RETRY_STATUSES = {401, 402, 403, 429, 502, 503}


def load_dotenv():
    """Load a `.env` file next to this script into os.environ (no dependency).
    Existing environment variables win, so docker/CI/explicit exports override."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not os.path.exists(path):
        return
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            quoted = re.match(r"""\s*(["'])(.*?)\1""", val)
            if quoted:
                val = quoted.group(2)
            else:
                # Drop an inline comment, the way Docker Compose does.
                val = re.split(r"\s#", val, maxsplit=1)[0].strip()
            os.environ.setdefault(key.strip(), val)


class Config(object):
    def __init__(self):
        self.odoo_base = os.environ["ODOO_BASE_URL"].rstrip("/")
        self.odoo_token = os.environ["ODOO_TOKEN"]
        self.hs_base = os.environ.get(
            "HINDSIGHT_BASE", "https://api.hindsight.vectorize.io").rstrip("/")
        self.hs_key = os.environ["HINDSIGHT_KEY"]
        self.tenant = os.environ.get("HINDSIGHT_TENANT", "default")
        self.bank_prefix = os.environ.get("BANK_PREFIX", "partner-")
        self.poll_interval = float(os.environ.get("POLL_INTERVAL", "5"))
        self.batch = int(os.environ.get("BATCH", "50"))
        # Synchronous recall endpoint (Odoo -> gateway) for live voice calls.
        self.recall_port = int(os.environ.get("RECALL_PORT", "8790"))
        # Total reflect budget shared across the requested banks; keep it under
        # the caller's tool timeout (ElevenLabs recall tool ~10s).
        self.recall_budget = float(os.environ.get("RECALL_BUDGET", "8"))


# --------------------------------------------------------------------------
# Odoo side (Hindsight JSON-RPC endpoints)
# --------------------------------------------------------------------------
def odoo_call(cfg, path, params):
    body = {"jsonrpc": "2.0", "method": "call", "params": params}
    url = f"{cfg.odoo_base}/connect_hindsight/{path}"
    resp = requests.post(url, json=body, timeout=30)
    resp.raise_for_status()
    data = resp.json()
    if data.get("error"):
        raise RuntimeError("Odoo RPC error: %s" % data["error"])
    result = data.get("result") or {}
    if isinstance(result, dict) and result.get("error"):
        raise RuntimeError("Odoo app error: %s" % result["error"])
    return result


# --------------------------------------------------------------------------
# Hindsight side
# --------------------------------------------------------------------------
def hs_headers(cfg):
    return {"Authorization": "Bearer %s" % cfg.hs_key,
            "Content-Type": "application/json"}


def is_retryable(exc):
    """True when the engine is unavailable rather than refusing one event."""
    if isinstance(exc, request_errors.HTTPError):
        return exc.response is not None \
            and exc.response.status_code in RETRY_STATUSES
    return isinstance(exc, request_errors.ConnectionError)


def bank_for(cfg, scope):
    cpid = (scope or {}).get("commercial_partner_id")
    return ("%s%s" % (cfg.bank_prefix, cpid)) if cpid else None


def hs_retain(cfg, bank, payload):
    item = {
        "content": payload.get("text") or "",
        "document_id": payload.get("dedup_key"),
        "context": "%s/%s" % (payload.get("domain"), payload.get("kind")),
    }
    if payload.get("occurred_at"):
        item["timestamp"] = payload["occurred_at"]
    if payload.get("tags"):
        item["tags"] = payload["tags"]
    url = "%s/v1/%s/banks/%s/memories" % (cfg.hs_base, cfg.tenant, bank)
    resp = requests.post(url, headers=hs_headers(cfg),
                         json={"items": [item], "async": False}, timeout=120)
    resp.raise_for_status()
    return resp.json()


def hs_reflect(cfg, bank, query, tags=None, timeout=120):
    body = {"query": query, "budget": "low", "max_tokens": 400}
    if tags:
        body["tags"] = tags
    url = "%s/v1/%s/banks/%s/reflect" % (cfg.hs_base, cfg.tenant, bank)
    resp = requests.post(url, headers=hs_headers(cfg), json=body, timeout=timeout)
    resp.raise_for_status()
    return resp.json()


# --------------------------------------------------------------------------
# Synchronous recall endpoint (Odoo -> gateway)
# --------------------------------------------------------------------------
# Live voice calls (connect_elevenlabs_memory) need an answer within the tool
# timeout, which the pull-based outbox/inbox loop cannot provide. Odoo POSTs the
# already-resolved banks + query here; the gateway reflects and returns merged
# context. The Hindsight key never leaves the service.
def handle_recall(cfg, body):
    """Reflect over the requested banks within one shared budget and merge.
    `body` = {"banks": [...], "query": str}. Returns {"context": str}."""
    banks = body.get("banks") or []
    query = body.get("query") or ""
    parts = []
    if query and banks:
        deadline = time.monotonic() + cfg.recall_budget
        for bank in banks:
            remaining = deadline - time.monotonic()
            if remaining <= 0.5:
                break
            try:
                data = hs_reflect(cfg, bank, query, timeout=remaining)
                text = ""
                if isinstance(data, dict):
                    text = (data.get("text") or data.get("answer")
                            or data.get("result") or "").strip()
                if text:
                    parts.append(text)
            except Exception as exc:
                log.warning("recall reflect failed for bank %s: %s", bank, exc)
    return {"context": "\n\n".join(parts)}


class _RecallHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path.rstrip("/") != "/recall":
            return self._reply(404, {"error": "not found"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            body = json.loads(raw or b"{}")
        except Exception:
            return self._reply(400, {"error": "bad request"})
        expected = self.server.cfg.odoo_token
        if not expected or body.get("token") != expected:
            return self._reply(401, {"error": "unauthorized"})
        try:
            self._reply(200, handle_recall(self.server.cfg, body))
        except Exception as exc:
            log.warning("recall error: %s", exc)
            self._reply(500, {"error": str(exc)})

    def log_message(self, *args):  # keep the poll-loop logs clean
        pass

    def _reply(self, code, obj):
        payload = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def serve_recall(cfg):
    httpd = ThreadingHTTPServer(("0.0.0.0", cfg.recall_port), _RecallHandler)
    httpd.cfg = cfg
    threading.Thread(target=httpd.serve_forever, name="recall-http",
                     daemon=True).start()
    log.info("recall endpoint listening on :%s", cfg.recall_port)
    return httpd


# --------------------------------------------------------------------------
# Cycles
# --------------------------------------------------------------------------
def process_outbox(cfg):
    res = odoo_call(cfg, "outbox/fetch",
                    {"token": cfg.odoo_token, "engine": "hindsight", "limit": cfg.batch})
    events = res.get("events", [])
    retained = failed = 0
    for ev in events:
        payload = ev.get("payload") or {}
        try:
            bank = bank_for(cfg, payload.get("scope"))
            if not bank:
                raise ValueError("no commercial_partner_id in scope")
            hs_retain(cfg, bank, payload)
            ack = {"ok": True}
            retained += 1
            log.info("retained event %s -> bank %s", ev["id"], bank)
        except Exception as exc:
            if is_retryable(exc):
                # Leave this and the later events pending for the next cycle.
                log.warning("engine unavailable at event %s, will retry: %s",
                            ev.get("id"), exc)
                break
            ack = {"ok": False, "error": str(exc)}
            failed += 1
            log.warning("retain failed for event %s: %s", ev.get("id"), exc)
        # Acknowledge at once: a restart in the middle of a slow batch must not
        # load the finished events again.
        odoo_call(cfg, "outbox/ack",
                  dict(ack, token=cfg.odoo_token, ids=[ev["id"]]))
    return retained, failed


def process_inbox(cfg):
    res = odoo_call(cfg, "inbox/fetch",
                    {"token": cfg.odoo_token, "engine": "hindsight", "limit": 10})
    requests_ = res.get("requests", [])
    done = 0
    for req in requests_:
        rid = req.get("id")
        body = req.get("request") or {}
        try:
            bank = bank_for(cfg, body.get("scope"))
            if not bank:
                raise ValueError("no commercial_partner_id in scope")
            if body.get("query_type") == "recall":
                url = "%s/v1/%s/banks/%s/memories/recall" % (cfg.hs_base, cfg.tenant, bank)
                response = requests.post(url, headers=hs_headers(cfg), timeout=120,
                                         json={"query": body.get("query") or ""})
                response.raise_for_status()
                ans = response.json()
                ans["text"] = "\n".join(
                    item.get("text") or "" for item in ans.get("results") or [])
            else:
                ans = hs_reflect(cfg, bank, body.get("query") or "",
                                 tags=body.get("tags"))
            answer, ok = {"text": ans.get("text"), "usage": ans.get("usage")}, True
        except Exception as exc:
            answer, ok = {"error": str(exc)}, False
            log.warning("%s failed for inbox %s: %s",
                        body.get("query_type") or "reflect", rid, exc)
        try:
            odoo_call(cfg, "inbox/answer",
                      {"token": cfg.odoo_token, "id": rid,
                       "answer": answer, "ok": ok})
        except Exception as exc:
            # Odoo offers the request again once the claim expires. Go on with
            # the other claimed requests.
            log.warning("cannot deliver the answer to inbox %s: %s", rid, exc)
            continue
        if ok:
            done += 1
            log.info("answered inbox %s -> bank %s", rid, bank)
    return done


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    load_dotenv()
    cfg = Config()
    once = "--once" in sys.argv
    log.info("gateway start | odoo=%s | hindsight=%s | bank_prefix=%s | once=%s",
             cfg.odoo_base, cfg.hs_base, cfg.bank_prefix, once)
    if not once:
        serve_recall(cfg)
    while True:
        try:
            retained, failed = process_outbox(cfg)
            answered = process_inbox(cfg)
            if retained or failed or answered:
                log.info("cycle done | retained=%s failed=%s answered=%s",
                         retained, failed, answered)
        except Exception as exc:
            log.error("cycle error: %s", exc)
        if once:
            break
        time.sleep(cfg.poll_interval)


if __name__ == "__main__":
    main()
