# ADR-103 — Oduist PBX

## Context

ADR-026 keeps an external customer's dialplan outside Connect. A dedicated
Asterisk installation also needs an owner for routing, media and rollback.
It must keep taking calls during an Odoo outage. A second web administration
system would duplicate users and would create conflicting writers.

## Decision

Keep external mode as the default. Ship Oduist PBX as an independent image
built from the Asterisk 24 LTS release and our Python AMI agent. Run both as
an unprivileged user. Only that image opts into managed configuration locally.
Keep AMI on loopback with a local random password. Never grant the remote
AMI proxy CLI permissions. Only the local agent executes fixed CLI operations.

One database owns one PBX. An administrator publishes a versioned, typed
snapshot of Asterisk-specific settings, endpoints, routes and media. The
agent pulls the published snapshot using the existing Bearer channel,
validates it, generates only known files and switches versions locally.
No remote shell, arbitrary config text, filenames or CLI commands. Keep
the last working version for rollback. Explicit activation avoids implicit
changes to a working external PBX on upgrade.

Keep PBX models in connect_asterisk per ADR-031. Reuse connect.schedule
(ADR-037), the ledger, users and JsSIP. Use local schedule windows so
routing does not wait on Odoo. Spool managed AMI events on disk and replay
them in order. Connect Admin owns the configuration and publication history.
Connect User may consult listed numbers, manage personal forwarding within
allowed destinations and access personal voicemail. Keep secrets and
configuration references out of directory results.

## Consequences

The Asterisk release and the agent protocol are explicit compatibility
boundaries. Configuration is eventually consistent. A saved draft is not
a live configuration. The UI distinguishes the requested and applied
versions. Existing sidecars keep their current AMI and HTTP contracts.
