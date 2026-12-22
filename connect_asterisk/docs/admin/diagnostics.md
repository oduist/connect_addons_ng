# PBX diagnostics

Only **Connect Admin** can inspect infrastructure and call diagnostics.
Use **Connect → Asterisk → Oduist PBX → Diagnostics** on a managed server.

## Registrations and latency

**PBX Health** shows the last observed state for each published SIP
provider and phone, plus the agent and storage. Clear the **Latest**
filter to inspect history. Search by phone, provider or local SIP name.
Filter by **Alerts and recoveries** to see incidents. A missing agent
report means the last SIP observations may be stale.

Phones report contact changes through AMI, including registrations that
end between two polls. At each successful status check the agent also
compares contacts and outbound registrations with the active configuration.
An invalid CLI response leaves the last observations in place. IP-based
providers without registration use their OPTIONS status. A provider with
qualification disabled has no measured latency. **Provider Latency**
charts the average SIP OPTIONS round trip in milliseconds. Stable
providers are sampled every five minutes. This tests signaling.

Administrators online in Odoo receive private warnings on provider failure,
low storage or a missing PBX report for more than three minutes. A recovery
generates a second notification. Phone changes are logged without popups.
Old readings expire after 30 days. The latest status is kept until replaced
or the peer is removed from the running configuration.

## Storage

Open **Status and Publication → Oduist PBX** to change the free-space
warning threshold (default 1,024 MiB) and inspect the state and media
volumes. A warning applies to the smaller free-space reading. Volumes
can share a filesystem, so do not sum their free space.

Configuration and state, queued event database files, recordings, voicemail
and Asterisk logs show logical file sizes refreshed about once a minute.
A bounded scan can undercount large or changing directories. In that case
Odoo marks the scan partial. Other files on the same filesystem can also
consume space. Check backups and recording upload before removing files.

## Inspect a call

Open an Asterisk call in **Calls** and select **PBX Diagnostics**. Each
line belongs to one channel. Group by **Channel** to distinguish the
caller, queue members and outbound provider. Use **Dialplan and routes**
to follow the selected destination, queue outcome and Dial result.
**Hangup** shows the cause reported by Asterisk. A cause of zero means
Asterisk did not supply a more specific cause.

**Asterisk log** contains the severity, source component, call tag and
known error category for matched notices, warnings and errors. It excludes
free-form log messages and application arguments. Log tags can repeat after
a restart. Use the channel and timestamp when correlating events. Log lookup
is best effort for unusually busy servers or calls longer than six hours.
After updating from an older image, restore the active publication from
**Configuration History** to regenerate the dialplan with correlation tags.
This keeps any unpublished edits out of the running configuration.

**Diagnostics → Call Quality** shows each media leg when Asterisk supplies
RTP statistics. Inspect packet counts, inbound loss, loss reported by the
other end, jitter and RTCP round-trip time in milliseconds. Use **Provider
legs** and search for the provider's source from **PBX Health** to examine
one trunk over time. Short calls can finish before an RTCP measurement.
Use **RTCP measured** to omit them from averages. The loss percentage is
the local loss count divided by packets received plus lost. It does not
estimate speech quality. Technical details expire after seven days and
media statistics after 30 days. Call history and recordings are separate.
