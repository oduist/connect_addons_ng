# connect-firewall-service

FreeSWITCH SIP brute-force protection service paired with the
`connect_freeswitch` Odoo module. See `specs/decisions/014-freeswitch-firewall-service.md`
for the architecture and `specs/decisions/015-firewall-token-controllers.md`
for the current auth model.

## Local build

Build a candidate from this directory. Follow [release instructions](../AGENTS.md)
when publishing a main-branch release.

```sh
docker build --platform linux/amd64 --provenance=false --sbom=false \
    -t oduist/freeswitch-firewall:local .
```

## Tests

The tests cover IP normalization, ESL event handling, settings changes,
dashboard statistics and unban reporting. They use mock kernel commands
and an in-process HTTP client. They live in `tests/` outside the Docker image.

```
python -m venv .venv && . .venv/bin/activate
pip install -e '.[test]'
pytest tests/
```

## Required environment variables

| Variable | Purpose |
|----------|---------|
| `ODOO_URL` | Base URL of the paired Odoo (e.g. `https://pbx.example.com`). The service appends `/freeswitch/firewall/api/*` paths to it. |
| `AGENT_TOKEN` | **Required.** Shared secret. Must match `connect.settings.firewall_service_token` in Odoo. Used as `Authorization: Bearer …` in both directions (this service → Odoo and Odoo → `/firewall/sync` on this service). The service exits at boot if unset. |
| `FS_ESL_HOST` | FreeSWITCH ESL host (default `127.0.0.1`). |
| `FS_ESL_PORT` | FreeSWITCH ESL port (default `8021`). |
| `FS_ESL_PASSWORD` | Use the same runtime ESL password as FreeSWITCH. |
| `HTTP_BIND_HOST`, `HTTP_BIND_PORT` | Explicitly bind to `127.0.0.1` and `8081` behind the host TLS proxy, including on older images. |
| `DASHBOARD_USER` | Basic auth user for the dashboard. |
| `DASHBOARD_PASSWORD` | Set a dedicated dashboard password at deployment time. |

The container must run with `--network host --cap-add NET_ADMIN` so it
can manage `iptables`/`ipset` on the host kernel.

## Runtime cache

The service stores the last-known runtime config at
`/var/lib/connect-firewall/config.json` (mount a volume to persist it
across restarts). When Odoo is unreachable at boot, the service restores
the cached switch and ports. Without a cached or explicit switch setting
it leaves existing rules alone until Odoo returns a configuration.
Timeout edits apply to new and refreshed entries. Turning the firewall
off detaches its INPUT hooks and pauses registration processing while
keeping the dashboard and heartbeat online.
