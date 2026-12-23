# Asterisk Integration

The `connect_asterisk` module connects Odoo to an **existing Asterisk
PBX** such as FreePBX, Issabel or plain Asterisk. In external mode
your administrator manages the dialplan. The agent forwards events
and originates calls. For a dedicated Asterisk server managed from
Odoo, see [Oduist PBX](oduist-pbx.md) or follow the illustrated
[Telnyx first call guide](telnyx-first-call.md).

## How it works

A thin sidecar agent (`oduist/asterisk-agent` Docker image) runs next
to your Asterisk. It holds the AMI connection, forwards call events to
Odoo, uploads call recordings, and executes click-to-call requests.
Both directions authenticate with one shared secret (the *Agent
Token*) carried as an `Authorization: Bearer` header.

The web phone (JsSIP) talks SIP over WebSocket **directly to your
Asterisk** — the agent is not in the media or signaling path.

## 1. Install the module

Install `connect_asterisk` like any Odoo addon. On install a random
Agent Token is generated automatically.

## 2. Configure Connect → Asterisk → Configuration → Settings

| Setting | Meaning |
|---------|---------|
| Asterisk Enabled | Allows incoming call events, recording uploads, server-side dialing and web phone registration on page load |
| Agent URL | Where Odoo reaches the agent, e.g. `http://pbx.lan:8082` |
| Agent Token | Shared secret; copy it into the agent's `AGENT_TOKEN` env var |
| AMI Host/Port/User/Password | How the agent reaches Asterisk AMI |
| Originate Context | Dialplan context for click-to-call (e.g. `from-internal`) |
| Upload Recordings | Agent uploads MixMonitor files after hangup |

Leave **Oduist PBX** off when connecting an existing server. Use the
address of your own agent and a unique token.

![Agent URL, AMI connection and originate context for an existing Asterisk server](images/pbx/agent-settings.png)

When Asterisk is disabled, Odoo acknowledges and skips new event batches.
Configuration and diagnostic requests remain available. Reload open web
clients after changing web phone or provider settings.

## 3. Create the AMI account on the PBX

Download the rendered snippet from
`/asterisk/api/manager_conf?token=<agent token>` or copy:

```ini
[connect-agent]
secret = <AMI password from Odoo>
deny = 0.0.0.0/0.0.0.0
permit = 127.0.0.1/255.255.255.255   ; or the agent's subnet
read = call,dialplan,user
write = originate,call,reporting
```

Add it to `manager.conf` (FreePBX: a custom include) and run
`asterisk -rx "manager reload"`. The `system` and `command` write
classes are deliberately not granted.

## 4. Run the agent

Set `ODOO_URL`, `AGENT_TOKEN`, `AMI_HOST` and `AMI_PASSWORD` in the
deployment environment. Set `AGENT_BIND_IP` to a private address on the
Docker host that Odoo can reach. Use `127.0.0.1` for a proxy on that host.

```bash
docker run -d --name connect-asterisk-agent \
  -e ODOO_URL -e AGENT_TOKEN -e AMI_HOST -e AMI_PASSWORD \
  -v /var/spool/asterisk/monitor:/var/spool/asterisk/monitor:ro \
  -v connect-asterisk-state:/var/lib/connect-asterisk \
  -p "${AGENT_BIND_IP:?Set AGENT_BIND_IP}:8082:8082" \
  oduist/asterisk-agent:2.2.1
```

Press **PING AGENT** in the settings form — the status fields should
show the agent version and *AMI connected*.

Topology notes:

- Agent → Odoo is outbound-only HTTPS and works behind NAT.
- Odoo → agent (click-to-call, AMI actions) requires the Agent URL to
  be reachable from Odoo (LAN, VPN or port forward). Events and
  recordings keep flowing even when it is not.
- Recording upload requires the monitor directory mounted into the
  agent container.
- Keep the state volume across restarts. The agent stores active channel
  IDs, recording paths, pending uploads and cached AMI configuration there.
  Restrict access to this volume to the agent administrator.
- The agent refreshes settings at startup, on sync and every minute by
  default. Turning off **Upload Recordings** blocks uploads in Odoo
  immediately. The agent pauses pending uploads and stops queuing new
  files when it receives the configuration. Set `RECORDINGS_ENABLED=false`
  in the container to disable the uploader locally even if Odoo enables it.
- If an Asterisk recording still exists in Odoo but has no audio, a Connect
  administrator can open it and select **Recover Asterisk Recording**.
  The original file must still exist in the mounted monitor directory.

## 5. Map users and endpoints

For each Odoo user create a **Connect User** (**Connect > Users**) and
add an **Endpoint** under **Connect > Asterisk > Endpoints** with the *Asterisk
Channel* of their phone (e.g. `PJSIP/101`). When adding an endpoint inline
from the Connect User form, the row shows `Endpoint Name` and `PJSIP/101` as
input placeholders. The endpoint matches AMI
events to the user and is dialed first on click-to-call. Optional
per-endpoint settings: originate context, auto-answer SIP header, SIP
transport. To let the dialplan route a DID to a user, map it under
**Connect > Asterisk > Numbers** (used by the `get_user_data_by_did` lookup).

If you want Odoo to manage SIP credentials, the
`/asterisk/api/sip_peers?token=...` route renders a pjsip wizard
config for all endpoints — include it from `pjsip_wizard.conf` with
`#exec curl`.

## Customizing the generated config (optional)

The snippets served by `manager_conf` and `sip_peers` are rendered from
editable Jinja2 templates under **Connect > Asterisk > Configuration >
Templates** (`sip_peer_header`, `sip_peer`, `manager_conf`). Each
template form documents its available variables, shows whether it has
been customized, and keeps the shipped default on a separate tab — a
**Reset to Default** button restores it at any time. Edit these when
your PBX needs extra pjsip wizard options or a different manager.conf
layout; changes take effect on the next config download.
Upgrades retain customized content. **Reset to Default** applies the latest
shipped version of that template.

## 6. Web phone (optional)

Enable *Web Phone* in the Asterisk settings and set the WebSocket URL
(`wss://pbx.example.com:8089/ws`). Requirements on Asterisk:
`http.conf` with TLS enabled, a pjsip WebRTC transport/endpoint
(transport `webrtc` on the Odoo endpoint generates a matching
`webrtc-user` wizard peer). The browser registers with the endpoint's
SIP user/password.

## Caller name lookup from the dialplan (optional)

```
exten => _X.,n,Set(CALLERID(name)=${CURL(https://odoo.example.com/asterisk/api/get_caller_name?number=${CALLERID(num)}&token=<agent token>)})
```

Similar routes: `get_partner_manager` (route the caller to their
salesperson) and `get_user_data_by_did` (DID → user dialstring).

## Troubleshooting

- `docker logs connect-asterisk-agent` — AMI connection and event flow
  (`AMI_TRACE=true` dumps raw events).
- `asterisk -rx "manager show connected"` — the agent's AMI session.
- Connect → Asterisk → Configuration → Settings → status fields are refreshed by
  agent heartbeats every 60 s.
- Stale active calls are healed automatically: the agent reconciles
  with `CoreShowChannels` once a minute and emits synthetic hangups.
  A failed or incomplete channel listing leaves calls active for the next
  check. Missing or growing recording files retry for up to 24 hours by
  default, independently of other uploads.
