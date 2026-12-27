# Oduist PBX

Use this mode for one dedicated Asterisk 24 LTS server per Odoo database.
The Oduist PBX image contains the server and its AMI agent. To keep the
dialplan on an existing PBX, leave **Oduist PBX** off and use the
[external agent](asterisk-setup.md).

For a new installation, follow [First call through Telnyx](telnyx-first-call.md)
to register a phone, publish two routes and check audio in both directions.

For Asterisk CLI or AMI calls through `Local/<number>@from-internal/n`,
upgrade the module and the PBX image together. The call log shows the
dialed number and the caller ID selected by the outbound route. The
dialplan channel ending in `;2` owns the recording. Keep `/n` to retain
the Local channel through the call.

## Trace a call without dialing

Open **Connect → Asterisk → Oduist PBX → Routing Map** as a Connect
administrator. **Applied** uses the last revision acknowledged by the
PBX. **Saved draft** uses saved configuration, including personal
forwarding. A warning identifies an old report or a pending publication.
Switch between the two configurations to compare the same dialed
number. Editing a draft does not change the applied map.

- For **Incoming**, select the primary provider for the inbound
  signaling address. Enter the DID as it appears after header selection
  and rewriting, or clear it to check the catch-all rule. Providers
  sharing this address use the same rule order.
- For **From a phone**, enter exactly what the employee dials.
  Include the leading plus if the route requires it. Extensions and
  parking numbers take priority. The provider step shows the rewritten
  number. A backup provider is tried on congestion or unavailability.
- Choose **Trace route**. Select a step to inspect its conditions and
  destinations. **Next steps** moves to a branch. **Trace extension**
  starts at that extension with its normal forwarding rules. Use the
  zoom and fit controls to navigate a large menu. On small screens
  follow the same branches in an indented list.

The map uses current names for reference. Rule numbers follow the
ordered configuration. Dashed steps mark the alternate schedule branch
at the last refresh. An intermediate cascade step bypasses personal
forwarding and queue escalation. Large maps mark where to continue
tracing. The map shows possible routing decisions. Use **Live Calls**
or a call's diagnostics to check actual availability and outcomes.

## Build a call application

Use **Extensions → New → Call application** for a short ordered
scenario. Only Connect administrators can edit and inspect its steps.
Choose whether to list the number in the directory. Drag steps to
reorder them. The application runs on Asterisk even if Odoo is down.

| Action | Behavior |
|---|---|
| If caller starts with | Route matching callers to the specified extension. Continue to the next step on a mismatch. A leading plus is significant. |
| Play sound | Play an uploaded prompt. A playback failure ends the call. |
| Say digits | Read 1–20 fixed digits, including leading zeros. |
| Pause | Wait 1–60 seconds. |
| Play hold music | Play the selected sound as hold music for 1–60 seconds. |
| Route to extension | Finish at another internal destination. |
| End call | Hang up. |

Use 1–24 steps. Finish with exactly one **Route to extension** or
**End call**. Pauses and hold music together can last up to 120 seconds.
The first media or pause step answers the channel. The call log keeps
this time separate from employee talk time. Caller ID can be spoofed.
Never use a prefix match to grant access to restricted services.

For example, route callers starting with a local office prefix to
reception. For everyone else, play the opening hours, say the department
number and route to a queue. Check both paths in **Routing Map → Saved
draft**. Publish after the upgraded agent reports support. Test by
dialing the application internally before assigning it to an inbound rule.

![Extension 605 with the ordered steps for the support greeting](images/pbx/application.png)

## Manage queues

Select **Call queue** under **Extensions**. Set **Wrap-up** to the time an
operator needs after a conversation (0–3600 seconds). Leave **Ring busy
phones** off to skip busy devices. For estimated wait announcements select
hold music, enable position announcements and enable the estimate. An
estimate depends on the queue's recent answered calls. A periodic prompt
uses a separate sound and interval (1–3600 seconds).

![Support queue 600 with two agents, a round robin strategy and reception voicemail](images/pbx/queue.png)

To escalate an unanswered call, choose a destination and 1–50 ringing
rounds. A round follows the selected strategy. After each failed round
the caller re-enters the queue, so their position may change. The total
timeout still applies. Zero keeps normal queuing. An intermediate inbound
cascade step follows the next matching rule instead.

For manual callbacks, choose a **Missed call owner** from the members.
After publication, missed incoming provider calls with a numeric caller
ID (7–15 digits) create one pending task per queue and number. A new missed
call increases the count. The next answered incoming call through that
queue resolves the open request. Clearing the owner disables new tasks
after publication. Administrators may reassign open tasks.

Check **Queue Availability** and **Queue Callbacks** under **Oduist PBX**.
The agent reconciles desired pauses on its next heartbeat. A paused
operator finishes an existing call. Check **Last Seen** if the phone
status is stale. An Odoo outage leaves local queue routing in place.

## Approve a mobile fallback

When assigning an extension to a new employee or linking the Connect user
to another Odoo account, review the extension and publish again. The change
clears personal forwarding, the approved mobile destination and coaching
permissions. The administrator's default destinations remain in place.
Clear **Listed** to hide an employee's Asterisk number from the phone
directories. Anyone who already knows the number can still dial it.

Moving a managed phone to another employee or changing the linked Odoo
account generates a new SIP password. Publish immediately, wait for the
active revision, then provision the phone again. The old device may still
be registered until the PBX applies the change and its contact expires.
Disconnect a returned device first. A restore that would reactivate a
retired phone or password is refused.

The directory switches numbers only when the PBX confirms a publication
or a restore. Before archiving an employee, remove or reassign their phone,
publish and confirm the new revision. Publishing a device still linked to
an archived account is blocked.

Select an employee under **Extensions**. Enter the mobile number in E.164
format with a leading plus, select an active outgoing route with a caller
ID and set the ring time. A prefix starting with a plus matches the full
number. Other prefixes match the digits alone. The digit count excludes
the plus. Check the strip and prepend settings before publishing.

The employee or a Connect administrator can opt in under **My Forwarding**.
Publish the change. On an unanswered direct call the PBX tries the approved
mobile before the employee's internal fallback. The provider receives
the route's caller ID. The normal backup rule applies. A queue member
attempt and an intermediate cascade step ring only the desk and web phones.
Changing the number, route assignment or owner clears the opt-in. Clear
both approval fields to withdraw permission, then publish again.

## Start the server

1. Install or upgrade **Oduist Connect** (4.6.4 or later) and **Oduist
   Connect Asterisk** (2.2.1) together. Upgrade the two modules in the same Odoo
   run to initialize the start times in the shared call history.
2. Read `env['connect.settings'].sudo().get_param('asterisk_agent_token')`
   in a private Odoo shell. Store the value as `ASTERISK_AGENT_TOKEN` in
   your deployment secret store. Set `ODOO_URL` to the HTTPS origin that
   selects this database. Never put the token in a URL.
3. Use `oduist/pbx:2.2.1` on a dedicated Linux AMD64 or ARM64 host.
   The standard image runs Asterisk and the AMI agent as the PBX user.
   The build sets read permissions for the static defaults even on a
   host with a restrictive umask. Keep runtime secrets out of the image.
   Run these commands from the repository root.

```bash
docker compose -f connect_asterisk/deploy/pbx/compose.yml pull pbx
docker compose -f connect_asterisk/deploy/pbx/compose.yml up -d --no-build
docker compose -f connect_asterisk/deploy/pbx/compose.yml exec pbx asterisk -rx 'core show version'
```

For a local source build, replace the pull and startup commands with
`docker compose -f connect_asterisk/deploy/pbx/compose.yml up -d --build`.
Upgrade the module and image together. The
[bridge firewall deployment](sip-firewall.md) requires its own image.

The PBX keeps AMI available while the agent finishes active HTTP
requests during shutdown. Wait for the upgraded agent's status report
before publishing a route that uses call applications or
[voice announcements](announcements.md).
Upgrading preserves active routes and does not start any outgoing calls.

The example uses host networking. Reserve UDP and TCP 5060 for SIP,
optional TCP 5061 for SIP TLS and
UDP 10000–10199 for RTP. Limit SIP to permitted phones and carriers.
Keep HTTP 8088 private. Use a TLS reverse proxy for the WebSocket path
`/ws`, or mount a readable `fullchain.pem` and `privkey.pem` through
`PBX_TLS_DIR` to enable WSS 8089. For a server behind NAT set
`PUBLIC_IP` and `LOCAL_NET` (IPv4 CIDR) together. Verify ICE and audio
from each network. The server reads transport settings at startup.

The agent listens on loopback TCP 8082 by default in Compose. Make it
reachable from Odoo through a private network or HTTPS proxy. The Docker health check follows the configured
agent address and port, including a private address in `HTTP_BIND_HOST`.
Keep AMI on loopback port 5038. The image generates its own AMI secret on each boot.
The agent polls Odoo even when Odoo cannot reach the agent directly.
Click-to-call from a desk phone and status checks require the reverse path.

On a dedicated Linux host, the optional [SIP firewall](sip-firewall.md)
can block repeated authentication failures on direct SIP connections.

## Oduflow service

Use `deploy/pbx/oduflow-preset.yaml` as a service template. First make
the tagged image available on the target host. Resolve the environment
placeholders from that installation and omit the TLS volume when using
a reverse proxy. Keep both data volumes across service updates. Route
the Odoo agent URL privately to port 8082. A host running another PBX
on the same SIP or RTP ports needs a dedicated server.

## Configure Odoo

1. Open **Connect → Asterisk → Configuration → Settings**. Enable
   **Asterisk** and **Oduist PBX**. Set **Agent URL** and save. Check the
   agent and Asterisk status. Enable recording uploads if required.
2. Create Connect users. In **Asterisk → Oduist PBX → Extensions** add one
   employee number per user. Save and select **Add phone**. Assign a unique
   channel such as `PJSIP/101`. Add a separate `PJSIP/web101` device for the
   browser and choose WebRTC. Set the WSS URL, SIP proxy and realm.
   Use the same extension for both devices. If the browser can reach the
   PBX media ports directly, clear **STUN Server** to avoid waiting for a
   STUN response. Keep a reachable STUN server for clients that need NAT
   discovery. Reload the browser and call `*43` to check two-way audio.
3. Use the same number list for queues, voice menus, voicemail and conferences.
   Reserve the configured parking range (default 7000–7020). Select an employee for each mailbox.
   For a queue, select employees, a strategy, the total timeout, the per-agent
   ring time and the destinations for an empty queue and timeout. To announce
   queue positions, select a hold track and set the interval in seconds.
   Zero disables announcements. The image includes English voice prompts.
4. Upload MP3, OGG, M4A, AAC or 8 kHz, 16-bit mono PCM WAV in **Sound Files**.
   The size limit is 10 MiB per file. Odoo keeps the original. During
   publication the managed image converts compressed audio with a single
   audio track to WAV. Keep compressed recordings within 10 minutes.
   A broken, unsupported or overlong track rejects the entire publication.
   The previous configuration remains active. Replace the sound and publish again.
   Assign a greeting and keys to a voice menu. Keys accept 1–15 digits,
   including leading zeros. **Allow listed employee extensions** lets
   callers dial published employee numbers as well. If a key already
   uses a listed number, both destinations must agree. Set **Menu attempts**
   to 1–10 (default 2). Invalid input and timeouts consume one attempt each.
   The last failure sends the caller to **No answer** or ends the call.
5. Add a provider. Use a static IP peer or set
   login and password. Enable registration if your operator requires it.
   **Use login in SIP From** places the login in the From header and sends
   caller ID in P-Asserted-Identity. Clear it for a provider that expects
   the caller ID in From. See [SIP profiles](sip-profiles.md) for shared IPs, TLS, media and header selection.
6. In **Call Routes**, order rules by priority. Start with the first match.
   For incoming calls, choose a provider and optionally a DID from **Numbers**.
   Leave the DID empty for a catch-all. Select a schedule and a closed
   destination if required. An optional greeting plays after the schedule
   check. For a phone or queue, set **Ring timeout** in seconds (0 uses
   the destination default). Enable **Try next matching rule if unanswered**
   to skip the destination's personal forwards and try the next matching
   rule on busy, no answer, unavailability, queue overflow or timeout.
   Leave it off on the last step. A closed schedule immediately sends
   callers to the closed destination.
   For outgoing calls set the prefix, digit count
   (zero accepts variable length), characters to strip, replacement prefix
   and caller ID. The backup provider is tried on congestion or unavailability.
   Managed click-to-call keeps the leading plus and zeros. Match the exact
   dial string in outgoing rules. The first employee answer starts dialing
   the destination. Talk time starts with the destination's answer.
   Without a matching rule the call is rejected.
7. Open **Status and Publication → Oduist PBX**. Set **Phone codes** and
   **Call parking** here. Use distinct codes, starting with * or #, that
   do not prefix each other or the echo test `*43`. The consultation abort
   code cannot start with `*2`, `*3` or `*4`, which Asterisk uses to complete,
   merge or swap the calls. Parking reserves the
   chosen extension plus the next 1–100 numbers. Set a return time of
   5–3600 seconds. A call rings back if nobody retrieves it in time.
   Under **Extensions**, assign each employee a pickup group from 0 to 63
   (default 1). All their devices can pick up other calls in that group.
   Choose default hold music
   for transfers and parking if needed. Select **Check and preview**.
   Review the destinations. Select **Apply configuration**. Wait until the
   active revision matches the number after # in **Published**. Inspect
   registrations and queues.
   Make a test call before admitting external traffic.

## Operations

When moving a number between employees, publish the change and wait for
the active revision to match. The agent identifies the revision on each
new channel so delayed events keep the original assignment. During a
configuration switch an unverified channel may have no employee listed.
Other providers can use the same internal numbers independently. After a
mailbox changes hands, publish a fresh plan. Restoring a revision with
the previous mailbox owner is blocked.

Saved edits are drafts. The agent waits for an idle PBX, replaces the
generated files, reloads modules and checks the active configuration.
A failed check restores the previous files. If recovery fails, inspect the
local logs and the stable directory before removing the `blocked` marker
under `/var/lib/connect-asterisk` and restarting the container.

Use **Configuration History** to publish an older snapshot as a new
revision. This also restores previous SIP credentials. The forms still
contain the last saved drafts. Review them before the next publication.
The schedule job regenerates 62 days of local intervals weekly. An expired
schedule uses the closed destination. Publish again after calendar edits.

Back up the Odoo database and filestore together with the settings and
messages volumes. Protect these backups as credentials and personal data.
To restore, stop the service, restore the matching volumes and database,
start the service, check the active revision and place a test call.
If only the database went back to an older copy, the PBX keeps its newer
revision and reports **Rejected: older than the active revision**. Restore
the matching settings volume, or publish until the number after # in
**Published** exceeds the active revision.
Monitor free space on both volumes. The status page warns below 1 GB of
free space, at 1,000 pending events or on a failed publication. Set
`RECORDING_DELETE_AFTER_UPLOAD=true` to remove local copies immediately
after successful upload. Alternatively set `RECORDING_RETENTION_DAYS` to
a number from 1 to 3650. The hourly cleanup targets only unchanged files
acknowledged since enabling retention, plus empty files from unanswered
calls. Zero retains them indefinitely.
This setting does not delete Odoo attachments. Voice messages are deleted
locally after upload and have separate permissions. A message for a
deleted Odoo user is discarded, and Odoo logs a warning.

Before restarting the service, wait for **Live Calls** to empty. Stop the
container normally and allow at least ten seconds for shutdown. The agent
stops accepting new requests, gives active HTTP requests up to three
seconds to finish and closes its event queue. A service restart still
interrupts any active calls.

Disabling management stops new publications. It does not erase the last
configuration or stop calls. Stop the service explicitly before retiring
the server. During an Odoo outage, phones can still call and the agent
buffers events on disk. Live Odoo lookups and Odoo actions need connectivity.
Keep the PBX clock synchronized with Odoo. The original Newchannel time
determines the call date on replay. The list's **Logged in Odoo** column
shows the import time. A missing, invalid or more than one minute fast
start time falls back to the Odoo clock.

## Back up, restore and upgrade

The archive contains both volumes, including credentials, pending events
and personal audio. Use a private, encrypted directory. The script runs
with the same Compose project and environment as the PBX. Drain calls,
stop new traffic and coordinate the database and filestore backup with
the PBX outage.

```bash
docker compose -f connect_asterisk/deploy/pbx/compose.yml stop pbx
sh connect_asterisk/deploy/pbx/archive.sh backup /private/pbx.tar.gz
docker compose -f connect_asterisk/deploy/pbx/compose.yml start pbx
```

On an empty server, restore the matching Odoo backup, secrets and TLS
mount first. Use a trusted archive and the same image version. Keep the
old server offline so only one agent can process calls.

```bash
docker compose -f connect_asterisk/deploy/pbx/compose.yml build pbx
sh connect_asterisk/deploy/pbx/archive.sh restore /private/pbx.tar.gz
docker compose -f connect_asterisk/deploy/pbx/compose.yml up -d
```

After a restore, check the active revision, re-register test phones,
place a two-way call and verify the journal and recording. To upgrade,
back up first and update **Connect** and **Connect Asterisk** together.
Upgrade both modules, then recreate the service with the matching image
and the same volumes. Check a call from before the upgrade in the journal.
Its start time should still match the original call date. If you reassign
an extension, verify that its previous owner can no longer open its
forwarding settings. For a downgrade restore the matching database and
volumes before starting the previous image.

## Selective call recording

**Upload Recordings** is the master switch. For Oduist PBX, clear
**Record by default** if you need to record only selected conversations.
Set **Recording Policy** on any employee extension or provider, preview
the rules and publish them. Existing installations keep their previous
behavior until you set an exception or turn off the default.

**Never record** on either side overrides **Record**, which overrides
the default. For shared incoming IPs the provider belongs to the matched
route. For a queue the employee is the member who answers. For a mobile
forward, the employee and the outgoing provider both participate.
Selective recording starts on the answering leg and stops when it leaves
the bridge. It covers direct calls, queue answers and outgoing calls.
If the agent misses part of the call during an AMI outage, loses a
recording boundary to queue overflow or cannot confirm that recording
stopped before a transfer,
it leaves the file on the PBX and logs **Withholding local recording**.
Review access to the local file and remove it under your retention policy.
Conferences, unrecognized endpoints and unanswered attempts do not start
a recording in this mode. Voicemail is separate. Apply your organization's
notice and consent requirements before enabling recording.
