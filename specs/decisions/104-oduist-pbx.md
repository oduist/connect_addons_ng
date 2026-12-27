# ADR-104 — Oduist PBX

## Context

[ADR-026](026-asterisk-sidecar-agent.md) keeps an external customer's dialplan outside Connect. A dedicated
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
([ADR-153](153-working-schedule.md)), the ledger, users and JsSIP. Use local schedule windows so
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

### Locally originated calls

For a root Local channel Asterisk assigns the linked ID to the control
half (`;1`). The dialplan, outbound caller ID and MixMonitor run on
`;2`. Counting both as participants would distort answer and transfer
detection. The managed agent pairs the two channel names against the
original linked ID and forwards the dialplan half as the root, retaining
its actual unique ID so recording upload and recovery agree. It normalizes
child links and forwards the dialplan half's NewCallerid event. Odoo owns
direction and number selection. Nested helpers and external sidecars keep
the existing Local filter.

### Optional SIP firewall

Use the AMI security stream and kernel ipset timeouts from the earlier
OdooPBX 4.0 design. A separate local service subscribes with a dedicated
read-only AMI identity and is the only container given NET_ADMIN. Asterisk
and the agent retain their existing permissions. Reuse the AMI client at
build time. Do not send authentication messages to the call ledger or
expose a privileged HTTP endpoint. Filtering continues without Odoo.

Scope enforcement to direct IPv4 SIP on the managed UDP/TCP listeners.
A challenge is normal in digest authentication. Count explicit failures
within a bounded time window and clear pending failures on successful
authentication. A single mistyped password should not disconnect an office
behind NAT. A successful registration must not permanently exempt an entire
address either. Leave exemptions to the operator. Drop only banned traffic,
preserving the host's decision on all other packets. A proxy needs a
separate policy at the point where the client address is known.

### Firewall management and bridge networks

Only Connect Admin can edit SIP policy, see bans, request release or read
the audit history. Save applies this small, validated policy independently
of dialplan publication. The local worker polls a Bearer-protected route,
reports observed kernel state and acknowledges the applied revision.
A release refers to a specific timed ban. Never interpret Odoo input as
an ipset command. Keep the last accepted policy during an Odoo outage.

On a dedicated host the firewall remains a separate container. Oduflow
bridge services have distinct network namespaces and cannot join another
service's namespace through the service API. Provide an opt-in derivative
of the PBX image for this topology. The launcher drops all capabilities
and switches to the PBX UID for the original process. Only the firewall
worker retains NET_ADMIN after rule setup. No host routing changes, Docker
socket or externally reachable control port. Existing images stay unchanged.

### Service access trials

Keep SIP authentication bans independent of service allowlists. A trusted
address bypasses automatic bans only. An allowed address must still pass
existing host policy. The firewall can only restrict fixed PBX listeners.

A saved access list is a draft. After preview, a 120-second trial runs in
a separate IPv4 nftables table. A timed kernel set directs TCP/UDP traffic
to the candidate chain, then expires back to the confirmed chain even if
Odoo or the worker dies. Replace only this table in one nft transaction.
Bind confirmation to the observed trial and worker session. Persist only
confirmed rules and reconcile their revision separately from the ban policy.
This keeps recovery independent of an HTTP path that an ACL can interrupt.

### Managed PBX diagnostics

Only Connect Admin can open infrastructure history, technical traces and
captures. Keep them out of the shared ledger. Operators can use their own
presence and callback jobs. Authorize those records by owner on the server.

The managed agent extends the authenticated PBX status report with optional
observations of the running configuration and bounded disk measurements.
Older agents can continue to report the original fields. Absence of a valid
measurement is unknown, never evidence of a registration failure. Use
changes and sampled latency for history. Send loss and recovery notifications
inside Odoo to administrators only. Keep the current reading separate from
the configured draft and expire old samples.

For call diagnostics, retain a short, structured trace of Asterisk events
correlated by channel ID, including decisions and end-of-call media counters.
Never forward arbitrary dialplan arguments, raw SIP headers, audio or
authentication material as diagnostics. SIP capture must be explicit, bounded
locally even during an Odoo outage, and limited to the managed PBX. Export
a reduced signaling trace, never a general network sniffer. Only the agent
can issue the fixed local operations. Expire the trace and export independently
of call history and recordings.

### Managed SIP profiles and shared inbound addresses

Keep transport, proxy, media, qualification and DTMF settings on the
managed provider and device. The snapshot carries typed options with
defaults for older publications. WebRTC keeps DTLS. Require TLS for SDES
so keys are never intentionally sent over a clear signaling transport.
A dedicated certificate mount opts into the direct SIP TLS listener.
Keep server verification enabled and fail publication if the requested
transport is absent. Extend both local bans and service ACLs to the listener.

An inbound IP address must identify exactly one endpoint. An explicit
shared ingress lets additional outbound accounts use that endpoint's
inbound policy and a common DID routing table. Do not select an endpoint
by a caller-controlled header alone. Resolve the incoming number and
caller after source identification using a fixed menu of headers,
bounded digits and prefix edits. Restrict destinations to published
routes. Keep the chosen provider in the technical trace and the normalized
numbers in the common history. This does not change external PBXs.

### Boundaries for caller input and follow-me routing

An incoming rule may try an employee or queue once, play a greeting
and continue on an unanswered attempt. A cascade owns its fallback order.
The final destination keeps normal forwarding. Schedule closure still
takes precedence over an open-hours greeting. The menu context includes
only fixed choices and explicitly listed employee destinations. Never
route an entered digit string into the outbound context.

A mobile fallback is an administrator-approved number and specific outbound
rule. Only the employee's own preference can activate that authorization
besides an administrator. Resolve and check the number at publication on
both sides of the contract. The phone never supplies an outbound target.
Keep call features and parking in the same versioned publication as the
dialplan. Web phone actions must use the active codes during a pending
publication. These additions default to the previous routing behavior.

### Convert audio only on the managed PBX

Odoo keeps approved source attachments and the immutable publication keeps
the same input bytes. Check signatures and size on upload. Decode compressed
sources once per asset while staging, before switching any live file. The
managed image alone carries PyAV. Run it in a separate process with a clean
environment, in-memory input, fixed demuxers, disabled URL protocols, a
short deadline and CPU, memory and output limits. A decoding failure leaves
the active publication intact. No converter is required in Odoo or on an
existing customer's AMI sidecar.

### Queue operations and callback ownership

Keep routing, announcements, in-call policy and escalation in the published
dialplan. Runtime agent availability changes separately. Each managed
heartbeat exchanges structured QueueStatus readings and desired pauses.
Resolve the queue and member against the last applied publication. Resolve
the interface again against the PBX's own AMI readings. The HTTP action
endpoint cannot submit a QueuePause command. Calls and queue timers remain
local during an Odoo outage.

Connect Admin controls the queue and chooses an optional callback owner
from its members. Publish that binding and tag the call with the queue
and revision so replayed AMI events honor the original assignment. Keep
one open task per queue and normalized caller. Repeated missed calls update
that task. Only an explicit operator action starts an outbound call, using
the existing Asterisk click-to-call checks. An answered return visit resolves
the open request. Operators can read and act only on their own availability
and assigned tasks. Rules, journal data and aggregate state stay admin-only.

### Supervisor controls and call surveys

Keep the live view inside Connect's dashboard design and the provider
module. Restrict its data, session audit and survey results to Connect
Admin. Supervision is off by default. In addition to admin membership,
require a published supervisor phone, a coachable employee and a route
with a caller notice. Only allow the exact connected employee channel
of an active two-party provider bridge. The managed agent verifies current
membership and bridge state locally before originating the supervisor leg.
No arbitrary AMI action, application, target pattern, file name or argument
is accepted from the UI. A separate dialplan context offers listen and
one-way whisper. Omit barge-in. The supervisor leg never becomes a
customer call or recording. Commit an append-only request with the reason
before dispatch and update it from correlated AMI lifecycle events.

A route can opt into a post-call satisfaction question. Only a caller
remaining on an answered inbound call can enter a 1–5 rating. Stop the
conversation recording first. Keep the score on the original channel
and exclude the prompt and voting time from talk time. Drop invalid
digits and timeouts. Never enable supervision or surveys on existing
routes during an upgrade.

### Selective recording, storage and disaster recovery

Keep the existing recording switch as a master stop. With no exceptions
the original root-channel MixMonitor continues unchanged. Selective mode
moves the decision to the answered PJSIP leg. The logical incoming route
determines the provider policy, including for shared-IP providers. The
actual answering device determines the queue member's policy. A refusal
wins over a request to record, then the default applies. Fail closed on
missing endpoint policies. Stop a selective recording as its bridge ends.
Do not grant AMI system write access to start recordings. Keep voicemail
and the existing unprivileged external PBX agent independent.

Store an optional S3-compatible recording archive in connect_asterisk,
independent of the Twilio extension. Connect Admin configures access,
retention and recovery. Archive keys and integrity evidence are private.
A new recording must survive a complete upload and read-back before
releasing the Odoo attachment. Serve verified audio through Odoo record
rules. Never use public objects or expose credentials or signed URLs to a
browser. Preserve call history after expiry. No bulk migration or deletion
of previous recordings on upgrade.

A full database backup needs privileges beyond telephony administration.
Keep the backup process outside the Odoo request path, with read-only
access to PBX state, spool and filestore, a PostgreSQL dump connection,
a separate backup destination and a public encryption recipient. Keep
the decryption identity offline. Ship opt-in scheduling and a restore
procedure for a fresh database and fresh volumes. Do not mount Docker
control sockets, forward other applications' data through the PBX agent
or make database exports available to Connect users.

### Desk phone enrollment

Discover supported phones when they contact Odoo for their own
configuration. Avoid scanning networks, trusting unauthenticated SIP
identity, or exposing a list of MAC addresses. A Connect administrator
issues short-lived credentials for one phone. Show the secret once and
keep a digest. Use HTTP Basic over verified HTTPS on a dedicated device
route. Keep credentials out of the path, query string and access logs.
This is separate from bearer-authenticated PBX agent APIs.

A device-reported model and MAC are discovery hints. A Connect Admin must
compare the MAC with the physical device, choose an employee endpoint and
explicitly approve it. Deliver only the selected account from the applied
revision. Refuse WebRTC, changed bindings and pending or stale PBX state.
Use a one-time MAC-specific file. Revoke the bootstrap credentials on
delivery or expiry. Keep an audit of issue, detection, approval and
delivery without retaining a second copy of the SIP password.

### Routing map

Offer a read-only projection of the acknowledged revision, even when
another revision is pending. Keep the draft as a separate explicit
selection using the publication validator. Compute route matches on
the Odoo server without an AMI request, an originate or a publication.
Only Connect Admin can request a map. Send an allowlist of labels and
branch conditions to the browser. Exclude credentials, conference
PINs, personal mobile numbers, media and raw snapshot records.
Use current directory names for orientation and keep routing decisions
bound to the selected plan. Agent-side dialplan generation stays local
to the image. Cover matching and forwarding semantics in regression tests.

### Constrained dialplan applications

Make a call application another extension type. Only Connect Admin can
edit or read its ordered `connect.asterisk.app.step` rows. The directory
continues to expose only a listed extension's number and name. Each
step is a tagged value with typed arguments. Support a fixed prompt,
digits, a pause, hold music, a caller-prefix branch and a final internal
destination or hangup. Caller ID is an untrusted routing hint and
never authorization. External calls still require existing routes.

Apply the normal graph checks to every branch and bound both step
count and waiting time. The PBX validates the instructions independently
and emits only built-in dialplan templates. Do not accept custom
application names, channel variables, scripts, file paths or AMI commands.
Advertise support in the managed status report before publishing an
application. Leave previous snapshots and unrelated deployments usable
without the new field. Keep edits, activation and rollback on the same
revision lifecycle as queues and menus.

### Opt-in outbound announcements

Separate a service announcement from employee click-to-call. Put the
prompt and the allowed route on the published PBX. Keep the consent
register, campaign membership and delivery log in Odoo, restricted to
Connect Admin. A campaign has an explicit review step, a manual start
and a limited sending window. No import may activate contacts, start a
campaign or undo a suppression. An opt-out applies to every campaign
in the database. Do not mix these service calls with employee history.

Use the authenticated managed heartbeat to claim one item when idle.
Validate the published revision, agent session, first matching route,
number, caller ID and time window. Bind the reply to a single poll.
Reserve each attempt durably before AMI Originate. Favor a missed
delivery over a duplicate if an acknowledgement is lost. No automated
retries, failover dialing, concurrent batches or scheduled starts.
Reboot or revision change pauses pending work for manual review.

Use an isolated, generated playback context. Map its AMI events to
fixed delivery outcomes and include only an opaque reference and
timestamps. A keypad acknowledgement is distinct from completing a
prompt. A recipient's refusal takes precedence over any other result.
Neither the general AMI proxy nor a phone can invoke this context.

### Calls replayed after an outage

The managed agent timestamps Newchannel before adding it to the durable
queue. Pass the original UTC time to the common ledger on creation
(ADR-073). Keep the original creation time of a pre-created click-to-call.
Use the same call start for the supervisor's elapsed time and reporting
periods. Restarting a PBX or draining its outbox cannot start a second
conversation or reset its clock.

### Employee reassignment

A saved draft can revoke access immediately. Grant access to an existing
managed phone only when its current owner also appears in the acknowledged
phone plan. Rotate the device secret when either side of the employee
link changes. Do not reactivate retired credentials by restoring an old
plan. The recorded user on a call leg remains historical, even if the
employee changes before Hangup. A SIP login identifies a device only on
its own channel. Numeric destinations belong to the published dialplan.

The agent reports the active `PBXRevision` with managed Newchannel and
Pickup events. It samples the revision at AMI intake, before events can
queue behind other work. Zero means the dialplan was switching or could
not be verified. No personal access is inferred in that case. Status
reports and the event outbox travel independently, so a report can arrive
on either side of the event. Wall clocks alone cannot identify the plan.
Use the immutable number and owner from the event's revision, subject to
current account and device checks. Older agents omit the field. For
these agents keep only stable bindings during publication and filter
replayed events by the acknowledgement time.

Managed numbers are local to Asterisk. Generic lookups made for other
providers must never grant access to an Asterisk subscriber. An audio
file follows its own call leg. Losing a recording boundary in the AMI
queue withholds the affected file from upload.

The shared recording's caller is a writable related field on the call.
Changing it on a single WAV would rewrite the whole conversation. Apply
an additional managed recording rule instead. While linkage is pending,
only infrastructure roles can read the WAV. When an answering channel
starts after the originator left, only its own answering employee can
read it as an operator. Capture this ordering on the channel at answer
time because multiple AMI events can share the same timestamp.

Persist the resulting audience on each recording. Deleting a channel
must not restore access through the caller relation. A missing answer
or an uncertain transfer boundary grants no caller access to that leg.
Classify older managed recordings conservatively on upgrade. Retain the
original WAV metadata and analysis. Remove only an exact, attributed
copy of restricted analysis from the shared call, without posting any
new message. Leg transcripts and summaries stay with the recording,
including when processed audio is removed. A new participant can join
the call after a leg has already ended, so the set of users visible at
the time of transcription alone cannot authorize publication.

On managed AMI reconnect, enqueue a boundary before processing the new
session. The outbox retains `PBXInterrupted` on the Hangup of each
affected leg. This identifies a potentially unobserved bridge even if
the entire transfer happened while AMI was offline. Restrict whole-call
audio and its analysis to infrastructure roles in that case. Selective
audio without a confirmed recording boundary stays local. A delay on
the separate Odoo delivery connection does not change this policy.
