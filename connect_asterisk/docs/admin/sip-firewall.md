# SIP firewall

This optional service watches local Asterisk Manager Interface (AMI) security
events and temporarily blocks direct SIP traffic from repeat offenders.
Local enforcement continues when Odoo is offline. It requires a dedicated Linux host, the
[Oduist PBX Compose deployment](oduist-pbx.md), ipset and the xt_set match
in the kernel. Leave it disabled on a shared host or when the PBX sees
a proxy IP instead of the real client. The rules apply to the entire
network namespace on IPv4 TCP and UDP port 5060. They do not cover IPv6,
WebRTC, RTP, SSH, the Odoo web interface or other ports.

## Manage the firewall from Odoo

Only Connect Admin can open **Connect → Asterisk → Oduist PBX → SIP Firewall**.
Enable managed Asterisk and install the worker below. Select **Refresh** to
read the latest report. **Offline** means no report in the last 30 seconds.
**AMI disconnected** means new authentication failures cannot be observed.

- **Policy** sets the failure threshold, window and ban duration. Enter one
  IPv4 address or network per line. Trusted entries exempt addresses from
  automatic bans and release existing matching bans. Blocked entries persist
  until removed from the list. The lists may not overlap. Keep office NAT,
  proxies and carrier addresses out of the blocked list.
- Save the form. **Pending** changes to **Active** after the worker applies
  the policy and confirms it in the next report. Allow two polls (normally
  ten seconds) and refresh. No dialplan publication is required.
- **Active bans** lists the observed timed bans, with up to 512 IPs reported
  per poll. Fix the device, then select **Unblock** and confirm. Refresh to
  check that the IP disappeared. Remove a manual block on **Policy** instead.
- **Event log** records policy changes, confirmations, observed bans and
  releases. Administrative requests include the acting user. A daily cleanup
  removes events older than 90 days. A short ban between polls may not appear.

## Oduflow bridge deployment

Build *firewall/Dockerfile.oduflow* from *connect_asterisk/deploy*. Use
this variant on a private bridge with NET_ADMIN on the PBX service. Keep
the existing state and spool volumes and add a dedicated volume mounted
at `/var/lib/oduist-firewall` for the last accepted policy. Keep ODOO_URL
and AGENT_TOKEN unchanged. Use HTTPS or an isolated internal network.
The image starts a separate firewall process in the PBX network namespace
and generates a read-only AMI login at startup. Do not enable privileged
mode. The worker does not need a published HTTP port.

## Enable on the dedicated host

Keep existing firewall restrictions. Only expose SIP to the networks that
need it. Inventory provider signaling addresses, office NAT and any SBCs
before enabling automatic bans. A ban affects all phones behind one IP.
Use the smallest trusted networks possible. An exemption never opens a
port closed by another firewall rule.

Create one local file outside the repository as root. The example uses
the PBX image's numeric group 999. Check the image's group with
`docker compose exec pbx id -g` if you built a different image.
Reuse the file on subsequent starts. The loopback AMI account has read
access to security events only. The existing agent keeps its own secret.

```sh
export PBX_FIREWALL_CONF=/etc/oduist/firewall/manager.conf
install -d -m 0700 /etc/oduist/firewall
python3 - <<'PY'
import os
import secrets
with open(os.environ["PBX_FIREWALL_CONF"], "x") as f:
    os.fchown(f.fileno(), 0, 999)
    os.fchmod(f.fileno(), 0o440)
    f.write("#include /var/run/asterisk/manager-local.conf\n"
            "[oduist-firewall]\nsecret=" + secrets.token_hex(32) +
            "\nread=security\nwrite=none\n")
PY
```

From `connect_asterisk/deploy/pbx`, keep the PBX environment and the same
Compose project and volumes. Persist the path and policy in the deployment
environment. The first activation recreates the PBX container to mount the
AMI file. Schedule it outside active calls.

```sh
export COMPOSE_FILE=compose.yml:compose.firewall.yml
export FIREWALL_ODOO_URL="$ODOO_URL"
docker compose config --quiet
docker compose build firewall
docker compose up -d
docker compose exec pbx asterisk -rx 'manager show user oduist-firewall'
docker compose ps
docker compose logs --tail 20 firewall
```

The health check verifies the AMI connection and both rules.
The service installs UDP and TCP DROP rules for each of the timed set
`oduist_pbx_ban4` and the manually blocked set `oduist_pbx_deny4`.
It never flushes INPUT or adds ACCEPT rules. The installer uses NET_RAW
for the iptables set match and SETPCAP to discard both setup capabilities.
The AMI worker retains only NET_ADMIN. The PBX receives no new capabilities.

## Local settings

Omit FIREWALL_ODOO_URL for local-only Compose operation. In managed mode
the following settings apply only until the first policy arrives. The
worker restores the cached Odoo policy after a restart. Copy any existing
trusted addresses into Odoo before enabling management.

| Environment variable | Default | Meaning |
|---|---|---|
| SIP_TRUSTED_NETWORKS | empty | Comma-separated IPv4 addresses or CIDRs, for example `192.0.2.5/32,198.51.100.0/28`. Private addresses are not implicitly trusted. |
| SIP_MAX_FAILURES | 5 | Failures per source before blocking, 1–100 |
| SIP_WINDOW_SECONDS | 60 | Rolling window, 1–3600 seconds |
| SIP_BAN_SECONDS | 3600 | Kernel expiry, 1–2147483 seconds |

Only InvalidPassword, InvalidAccountID and ChallengeResponseFailed count.
ChallengeSent is normal during registration. Successful password authentication
clears pending failures for the IP. Changing the environment requires
`docker compose up -d --no-deps firewall`. This clears pending counters
and releases newly trusted addresses. Other bans expire in the kernel
even if the service stops. A host reboot clears the set.

## Inspect and unblock

```sh
docker compose exec firewall ipset list oduist_pbx_ban4
docker compose exec firewall iptables -nvL INPUT
docker compose exec firewall ipset del oduist_pbx_ban4 192.0.2.5 -exist
```

Use the actual IP in the last command. Correct the phone configuration
before releasing the IP. After reloading a host firewall, verify the four
rules and restart the service if necessary.

## Remove

Stop the worker before removing all four dedicated rules and both sets.
This releases all remaining bans. Return to the base Compose file to
remove the extra AMI identity on the next PBX restart.

```sh
docker compose stop firewall
docker compose run --rm --no-deps firewall remove
docker compose rm -f firewall
unset COMPOSE_FILE
docker compose -f compose.yml up -d pbx
```
