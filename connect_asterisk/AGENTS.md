# connect_asterisk

[Design and contracts](../specs/connect_asterisk.md)

Separate [external AMI integration](../specs/decisions/026-asterisk-sidecar-agent.md) from
[managed PBX](../specs/decisions/104-oduist-pbx.md). Keep customer-owned dialplans intact.
Gate managed endpoints on managed mode.

Check `controllers/webhooks.py` and `controllers/agent_api.py` separately. Preserve the
legacy lookup token path without logging query strings. Test both sides of AMI and HTTP
changes, including `deploy/agent/tests/`.

Evaluate agent, PBX, firewall and backup image inputs independently. For agent releases
follow the [multi-architecture build](deploy/agent/README.md) for amd64 and arm64 using the
short manifest version.
