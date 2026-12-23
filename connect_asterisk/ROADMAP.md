# Oduist PBX roadmap

Track the dedicated Asterisk server, its agents and the Connect Asterisk
module here. Odoo owns configuration. Asterisk must keep taking calls
during an Odoo outage. Keep the existing external PBX integration usable
independently. See [ADR-104](../specs/decisions/104-oduist-pbx.md).

The milestones are proposed product targets, not published image tags.
Check off a task when it is implemented, documented and tested. P0 covers
operations and security, P1 covers call handling and storage, and P2
covers optional integrations. The [MikoPBX 2026.11.1 comparison](https://github.com/mikopbx/Core/releases/tag/2026.11.1)
is a feature reference only. Keep the implementation independent.

PBX image `oduist/pbx:2.2.1` includes the managed agent for all
scheduled milestones through 3.0, call applications and opt-in
announcements on Linux AMD64 and ARM64. Upgrade Connect (4.6.4 or later)
and Connect Asterisk together. Firewall and backup workers are optional
deployments. The [2.2.1 verification report](../specs/oduist_pbx_2_2_1.md)
records image digests, the Odoo test matrix, known co-installation
failures, call load, firewall checks and recovery results.

## Baseline (2.2.0, PBX image 2.2.0-r1)

- [x] Asterisk 24 LTS, AMI agent, fixed local CLI operations, configuration
  preview, versioned publication, rollback and offline event delivery.
- [x] SIP trunks, inbound DID and catch-all rules, outbound rewriting,
  caller ID, backup carrier, working hours and closed destinations.
- [x] Desk and WebRTC phones, click-to-call, personal internal forwarding,
  blind and attended transfers, pickup and parking.
- [x] Five queue strategies, position announcements, hold music, empty
  and timeout destinations, single-digit IVR, voicemail and conferences.
- [x] Call and channel history, recording uploads, transcription and AI
  summaries through Connect. CRM, Helpdesk, Sales and HR use the matching
  Connect add-ons.

## Recovery (PBX image 2.2.0-r4)

- [x] Preserve the original call times during offline replay. Verified two
  SIP calls, 47 queued events and one recording through a PBX restart
  with Odoo offline.
- [x] Finish in-flight HTTP requests before stopping AMI. Verified an
  active CoreStatus request during a normal container stop.

## 2.3.0 • Security (P0)

- [x] [Detect repeated SIP authentication failures](docs/admin/sip-firewall.md) through AMI, enforce
  expiring IP bans locally with ipset, exempt trusted networks and
  support inspection and early release. Test with an isolated Linux PBX.
- [x] Manage bans, manual block lists, trusted IPs and subnets from Odoo.
  Show reason, timestamp and expiry. Audit administrative actions.
- [x] Add service-specific ACLs, preview, safe application and rollback.
  Exercise carrier, office NAT and reverse-proxy scenarios.

## 2.4.0 • Diagnostics (P0)

- [x] Track provider registration, latency and call quality over time.
  Alert on loss and recovery. Keep per-device registration history.
- [x] Open filtered Asterisk logs, linked channels, dialplan decisions,
  SIP messages and hangup causes from a call. Limit access and retention.
- [x] Add time-limited sanitized SIP PCAP capture, export and cleanup.
- [x] [Break disk use down by category and alert on low space.](docs/admin/diagnostics.md)

## 2.5.0 • SIP (P1)

- [x] Configure outbound proxy, SIP TLS, SRTP, codec preferences, NAT,
  qualification and DTMF per provider and endpoint.
- [x] Extract DID and caller ID from selectable SIP headers with tested
  matching and rewriting rules. Handle providers sharing an IP.

## 2.6.0 • Call routing (P1)

- [x] Cascade inbound rules on no answer with per-rule timeout and greeting.
- [x] Allow extension dialing in IVR, multi-digit choices and configurable
  retries. Keep external destinations outside arbitrary caller input.
- [x] Forward to an employee's mobile through authorized outbound routes.
- [x] Configure pickup groups and transfer, pickup and parking codes.
- [x] Accept MP3, OGG, M4A and AAC and convert to the supported PCM WAV format.

## 2.7.0 • Queues (P1)

- [x] Add wrap-up time, agent status and in-call policy, estimated wait
  announcements, periodic prompts and escalation after unanswered attempts.
- [x] Queue callbacks for missed calls and avoid duplicate callbacks.

## 2.8.0 • Supervisor (P1)

- [x] Live call and queue dashboard, operator statistics and presence.
- [x] Permission-controlled listening and whisper coaching with audit history.
- [x] Post-call satisfaction survey and reports.

## 2.9.0 • Storage (P1)

- [x] Select recording policy by employee and provider.
- [x] Support S3-compatible storage, retention, playback and recovery.
- [x] Automate scheduled off-host backups of PBX state, Odoo database
  and filestore. Verify restore into a clean environment.

## 3.0.0 • Provisioning (P2)

- [x] [Discover supported desk phones and provision their SIP configuration
  from Odoo](docs/admin/provisioning.md). Tested with simulated Yealink
  HTTPS requests and a SIP client registering against Asterisk.

## Additional features (P2)

- [x] [Graphical routing map](docs/admin/oduist-pbx.md#trace-a-call-without-dialing)
  for applied and draft configurations with incoming and outgoing number tracing.
- [x] [Constrained dialplan application editor](docs/admin/oduist-pbx.md#build-a-call-application)
  with validated steps and internal destinations.
- [x] [Outbound voice announcements](docs/admin/announcements.md) with
  opt-in review, a delivery log and recipient opt-out. Verified against
  an isolated SIP peer with acknowledgement, opt-out and no key pressed.

## Additional candidates (P2, unscheduled)

- [ ] IAX2 interoperability if a deployment requires it.

The [reference add-on catalog](https://docs.mikopbx.com/mikopbx/modules/miko)
lists active calls, phone provisioning, missed-call callbacks, campaigns,
surveys, routing maps and backups separately from the base PBX.
