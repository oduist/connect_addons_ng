# connect_livekit

[Design and contracts](../specs/connect_livekit.md)

Keep provider configuration admin-only and guest room access scoped to the guest link.
Verify signed webhooks and short-lived participant grants. Check room, SIP and agent flows
separately.

The worker and recording uploader share `oduist/livekit-agent`. Run `deploy/agent/tests/`
and follow the [agent build](deploy/agent/README.md) for amd64 and arm64. Keep upstream
server, SIP and Egress pins independent.
