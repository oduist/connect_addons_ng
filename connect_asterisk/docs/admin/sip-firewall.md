# SIP firewall

This optional service watches local Asterisk Manager Interface (AMI) security
events and temporarily blocks direct SIP traffic from repeat offenders.
Local enforcement continues when Odoo is offline. It requires a dedicated Linux host, the
[Oduist PBX Compose deployment](oduist-pbx.md), ipset and the xt_set match
in the kernel. Service access also requires nftables. Leave it disabled on a shared host or when the PBX sees
a proxy IP instead of the real client. The rules apply to the entire
network namespace on IPv4 TCP and UDP port 5060 and TCP 5061. They do not cover IPv6,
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

![SIP firewall policy with five failures in sixty seconds and a one-hour ban](images/pbx/firewall-policy.png)

## Service access and rollback

**Service access** limits each IPv4 listener to a list of source networks.
It is separate from authentication bans. A blank list leaves existing host
rules in charge. A trusted SIP address must still pass the access list.
A service list cannot override a ban or open an otherwise closed port.

| Listener | Include in a restricted list |
|---|---|
| UDP and TCP 5060 | Carrier signaling ranges and office NAT addresses |
| TCP 5061 | Direct SIP TLS clients and encrypted carrier connections |
| TCP 8088 | The reverse proxy's address as seen by the PBX |
| TCP 8089 | Direct secure WebSocket clients when configured |
| UDP 10000–10199 | Media relays, office NAT and direct WebRTC peers |
| TCP 8082 | Odoo or its proxy when using the default agent port |

1. Enter one address or CIDR per line. **Save** records a draft only.
   Include every required source. Media ranges may differ from SIP ranges.
2. Enter an optional source IP and select **Preview changes**. The report
   evaluates the draft only. It cannot predict upstream routing or firewall
   rules. Changes to the draft invalidate the preview.
3. Choose **Try for 120 seconds**. **Refresh** until the trial is active.
   Test registration, both audio directions, the web phone and the agent.
4. Choose **Keep rules** with more than ten seconds left and refresh until
   the worker confirms. **Roll back now** cancels a trial. If unconfirmed,
   the kernel returns to the previous rules automatically, even if the worker
   stops. A restarted worker also restores the last confirmed policy.
5. After confirmation, **Load previous as draft** brings back the prior
   lists for a new preview and trial.

In this lab preview, only the carrier at `192.168.117.5` can reach SIP.
The phone at `192.168.117.4` would lose service. Add the phone network
and preview again before trying the rules.

![Service access preview showing that the test source would lose SIP and agent access](images/pbx/service-access.png)

The worker manages only the **ip oduist_acl** table. On a shared network
namespace its rules also affect other applications on the same ports.
Loopback and ports outside the table are unchanged. During an incident use
the host console to inspect `nft list table ip oduist_acl`. Never flush
the host ruleset. A full host firewall reload may require a worker restart.

## Oduflow bridge deployment

Build *firewall/Dockerfile.oduflow* from *connect_asterisk/deploy*. The
bridge pins the multi-platform digest of `oduist/pbx:2.2.1`. Rebuild the
bridge when upgrading the PBX. Changing the `latest` tag leaves a running
bridge unchanged.

Use this variant on a private bridge with NET_ADMIN on the PBX service. Keep
the existing state and spool volumes and add a dedicated volume mounted
at `/var/lib/oduist-firewall` for the last accepted policy. Keep ODOO_URL
and AGENT_TOKEN unchanged. Use HTTPS or an isolated internal network.
The image starts a separate firewall process in the PBX network namespace
and generates a read-only AMI login at startup. Do not enable privileged
mode. The worker does not need a published HTTP port. Wait for live calls
to end before stopping the service. Allow at least ten seconds for the
agent to finish pending HTTP requests and shut down Asterisk.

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
| SIP_BLOCKED_NETWORKS | empty | Comma-separated IPv4 addresses or CIDRs to block permanently in local-only mode. They must not overlap trusted networks. |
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
