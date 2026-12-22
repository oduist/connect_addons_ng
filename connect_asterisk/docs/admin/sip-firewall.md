# SIP firewall

This optional service watches local Asterisk Manager Interface (AMI) security
events and temporarily blocks direct SIP traffic from repeat offenders.
It runs independently of Odoo. It requires a dedicated Linux host, the
[Oduist PBX Compose deployment](oduist-pbx.md), ipset and the xt_set match
in the kernel. Leave it disabled on a shared host or when the PBX sees
a proxy IP instead of the real client. The rules apply to the entire
network namespace on IPv4 TCP and UDP port 5060. They do not cover IPv6,
WebRTC, RTP, SSH, the Odoo web interface or other ports.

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
docker compose config --quiet
docker compose build firewall
docker compose up -d
docker compose exec pbx asterisk -rx 'manager show user oduist-firewall'
docker compose ps
docker compose logs --tail 20 firewall
```

The health check verifies the AMI connection and both rules.
The service installs two DROP rules for the timed set `oduist_pbx_ban4`.
It never flushes INPUT or adds ACCEPT rules. The installer uses NET_RAW
for the iptables set match and SETPCAP to discard both setup capabilities.
The AMI worker retains only NET_ADMIN. The PBX receives no new capabilities.

## Tune the policy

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
before releasing the IP. After reloading a host firewall, verify the two
rules and restart the service if necessary.

## Remove

Stop the worker before removing both dedicated rules and the timed set.
This releases all remaining bans. Return to the base Compose file to
remove the extra AMI identity on the next PBX restart.

```sh
docker compose stop firewall
docker compose run --rm --no-deps firewall remove
docker compose rm -f firewall
unset COMPOSE_FILE
docker compose -f compose.yml up -d pbx
```
