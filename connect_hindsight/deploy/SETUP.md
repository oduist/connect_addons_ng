# Oduist Memory setup (Hindsight engine) — manual

A step-by-step "from zero to working" guide for the pair **Odoo `connect_hindsight` + the Hindsight gateway**.

---

## 0. How it works (30 seconds)

Odoo **never calls** the memory engine. Everything works on a pull model:

```
message_post / write  ──►  connect.hindsight.outbox (pending)        ── Odoo only writes cheap rows
                              ▲
   the Hindsight gateway pulls ┘   POST /connect_hindsight/outbox/fetch  (+ /ack)
        │
        ▼  retain into the bank partner-<commercial_partner_id>
   Hindsight Cloud (https://api.hindsight.vectorize.io)

        │  reflect
        ▼
   POST /connect_hindsight/inbox/answer  ──►  connect.hindsight.inbox (done)   ── the answer is stored in Odoo
```

Three components:
1. **Odoo** with the `connect_hindsight` module installed (correspondence capture → `connect.hindsight.outbox`).
2. **The gateway** `hindsight_gateway.py` (this directory) — a separate process that polls Odoo and loads events into Hindsight.
3. **Hindsight** — the external memory engine (key `hsk_...`).

Auth between the gateway and Odoo — the shared token (Connect settings `memory_service_token`).

---

## A. The Odoo side

### A.1. Install the `connect_hindsight` module

In Oduflow:
```
pull_and_apply(env_name="<environment>", install="connect_hindsight")
```
or in the Odoo UI: **Apps** → find `connect_hindsight` → Install.

Verify:
```python
# run_odoo_shell
mod = env['ir.module.module'].search([('name','=','connect_hindsight')])
print(mod.state, mod.latest_version)   # installed  19.0.x.x
```

### A.2. Configure the parameters

**Connect → Hindsight → Configuration → Settings** (requires *Connect / Administrator* rights). The **Hindsight** page:

| Field in the UI | connect.settings field | Value |
|---|---|---|
| **Enable memory capture** | `memory_enabled` | ✅ enable (the capture master switch) |
| **Memory service token** | `memory_service_token` | **any random string** — must **match** the gateway's `ODOO_TOKEN` |
| Default engine | `memory_default_engine` | `hindsight` |
| Outbox retention (days) | `memory_outbox_retention_days` | `7` (a daily cron cleans the `payload` of sent rows, leaving a thin tombstone for dedup; `0` = don't clean) |
| Memory service URL | `memory_service_url` | optional in the pull model (Odoo doesn't call out); can be left empty |

> The keys to Hindsight itself (`hsk_...`) are **not stored in Odoo** — they live only in the gateway (ADR-009).

The same way (without code):
```python
# run_odoo_shell
S = env['connect.settings']
S.set_param('memory_enabled', True)
S.set_param('memory_service_token', '<random_token>')
S.set_param('memory_default_engine', 'hindsight')
S.set_param('memory_outbox_retention_days', 7)
env.cr.commit()
```

---

## B. The gateway side (this directory `connect_hindsight/deploy/`)

Use the gateway from the same revision as the installed addon. Set
`ODOO_BASE_URL` to the instance URL without the `/connect_hindsight/` prefix.

### B.1. Fill in `.env`

```bash
cd connect_hindsight/deploy
cp .env.example .env
```

```ini
# --- Odoo ---
ODOO_BASE_URL=http://localhost:50004      # the Odoo database URL
ODOO_TOKEN=<the same token as the Memory service token in Odoo>

# --- Hindsight ---
HINDSIGHT_BASE=https://api.hindsight.vectorize.io
HINDSIGHT_KEY=hsk_...                      # your Hindsight key
HINDSIGHT_TENANT=default

# --- Behavior ---
BANK_PREFIX=partner-                       # bank = partner-<commercial_partner_id>
POLL_INTERVAL=10                           # seconds between cycles
BATCH=50
```

Critical: **`ODOO_TOKEN` must match `memory_service_token`** in Odoo (Connect → Hindsight → Configuration → Settings) — otherwise every call returns `unauthorized` and the gateway logs `Odoo app error: unauthorized`.

### B.2. Get the Hindsight key

The `hsk_...` key is issued in the Hindsight dashboard (vectorize.io). It lives **only** in the gateway's `.env` (in `.gitignore`, never committed).

### B.3. Start the gateway

Dependencies — just `requests`.

**Option 1 — locally (dev):**
```bash
python3 -m venv .venv && .venv/bin/pip install requests
.venv/bin/python hindsight_gateway.py          # poll loop
.venv/bin/python hindsight_gateway.py --once   # one cycle (for a check)
```

**Option 2 — Docker Compose (persistent, as in the README):**
```bash
docker compose up -d --build
docker compose logs -f
```
⚠️ On macOS/Docker Desktop `ODOO_BASE_URL=http://localhost:50004` **won't work** from inside the container
(`localhost` there is the container itself). Put a `docker-compose.override.yml` next to it (it's in `.gitignore`):
```yaml
services:
  memory-hindsight-gateway:
    environment:
      ODOO_BASE_URL: http://host.docker.internal:50004
    extra_hosts:
      - "host.docker.internal:host-gateway"
```

**Option 3 — autostart on macOS (launchd), if you need a daemon that survives a reboot:**
create `~/Library/LaunchAgents/com.oduist.memory-hindsight.plist` with `ProgramArguments` =
`[<absolute path>/.venv/bin/python, <absolute path>/hindsight_gateway.py]`,
`WorkingDirectory` = `connect_hindsight/deploy`, and `launchctl load`.

---

## C. End-to-end check

1. **The gateway sees Odoo and Hindsight** — in the startup log:
   `gateway start | odoo=http://... | hindsight=https://api.hindsight.vectorize.io ...`

2. **Create a test event** ( Odoo shell ):
```python
import hashlib
text = "End-to-end setup connectivity check."
env['connect.hindsight.outbox']._enqueue({
    'event_id': 'evt-setup-test-0001',
    'dedup_key': 'setup-test-0001',
    'content_hash': 'sha256:' + hashlib.sha256(text.encode()).hexdigest(),
    'domain': 'partner', 'kind': 'message',
    'text': text, 'occurred_at': '2026-06-17T12:58:00Z', 'tags': ['setup-test'],
    'scope': {'commercial_partner_id': 2},
    'source': {'model': 'res.partner', 'res_id': 2},
})
env.cr.commit()
```

3. **After `POLL_INTERVAL` seconds** the `connect.hindsight.outbox` row should go `pending → sent`, and the gateway log should show `retained event ... -> bank partner-2`.

4. **The fact reached Hindsight** — the `fact_count` of the bank `partner-2` grew:
```bash
curl -s "https://api.hindsight.vectorize.io/v1/default/banks" \
  -H "Authorization: Bearer hsk_..."
```

Reflect check (inbox): create a request in the Odoo shell. The gateway answers via Hindsight reflect and writes the `answer`.
```python
env['connect.hindsight.inbox']._submit(
    query='What do we know about this customer?', scope={'commercial_partner_id': 2})
env.cr.commit()
```

---

## D. If something doesn't work

| Symptom | Cause / fix |
|---|---|
| `outbox` piles up in `pending` | the gateway isn't running, or `ODOO_TOKEN ≠ memory_service_token` (the gateway logs `Odoo app error: unauthorized`), or the gateway can't reach Odoo |
| Odoo auth errors in the gateway log | compare `ODOO_TOKEN` and `memory_service_token` character by character |
| `engine unavailable ... 401/403` | an invalid `HINDSIGHT_KEY`. Events stay `pending` and load once the key is fixed |
| `retain failed ... no commercial_partner_id in scope` | an event without `scope.commercial_partner_id` — the gateway doesn't know which bank to put it in |
| The gateway is running but the log is empty | stdout is block-buffered in a non-tty; run with `python -u` or via a terminal to see logs live |
| `outbox` is duplicated | auto-capture of `message_post` is enabled in `connect.hindsight.outbox` — that's normal; dedup by `(dedup_key, content_hash)` in `_enqueue` + by `document_id` in Hindsight |
| GET `/v1/.../banks/<id>` → 405 | this endpoint doesn't support GET of a single bank; use GET `/v1/<tenant>/banks` (the list) |
| The Hindsight / Settings menus aren't visible | Check Connect administrator rights (`connect.group_admin`) |

Running a single cycle for quick diagnostics:
```bash
cd connect_hindsight/deploy && .venv/bin/python hindsight_gateway.py --once
```
