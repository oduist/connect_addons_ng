# PBX diagnostics

Only **Connect Admin** can inspect infrastructure and call diagnostics.
Use **Connect → Asterisk → Oduist PBX → Diagnostics** on a managed server.

After an Odoo outage, the agent can deliver audio and call events at the
same time. The minute health job links pending recordings and voicemail
to completed channels in batches of 200. Allow the event queue to drain
before investigating missing call links.

After a click-to-call timeout the agent may still deliver the call.
Odoo leaves the request queued without retrying. It closes an unconfirmed
request only after at least five minutes and at least a minute beyond the
ring timeout, once a recent heartbeat confirms AMI connectivity and the
PBX reports zero active channels and zero pending events.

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

![PBX Health showing a registered browser phone, an offline desk phone and the latest agent report](images/pbx/health.png)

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

For applications and voice menus, follow **ReadExten**, **Playback**,
**SayDigits**, **Wait** and **MusicOnHold** in the dialplan trace.
Only the action name, context and priority appear. Compare these with
the application steps in the routing map.

**Diagnostics → Call Quality** shows each media leg when Asterisk supplies
RTP statistics. Inspect packet counts, inbound loss, loss reported by the
other end, jitter and RTCP round-trip time in milliseconds. Use **Provider
legs** and search for the provider's source from **PBX Health** to examine
one trunk over time. Short calls can finish before an RTCP measurement.
Use **RTCP measured** to omit them from averages. The loss percentage is
the local loss count divided by packets received plus lost. It does not
estimate speech quality. Technical details expire after seven days and
media statistics after 30 days. Call history and recordings are separate.

## SIP capture

1. Open **Diagnostics → SIP Captures** and choose **Capture SIP for 30 seconds**.
   Confirm that you are authorized to collect signaling metadata for this PBX.
2. Wait for **Capturing** and reproduce the call. Select **Refresh** to
   check the result. If necessary, **Stop and discard** cancels the request
   and rejects the result even if the agent has gone offline.
3. When **Ready**, check the **Packets** count and download the sanitized
   PCAP. Select a matched message
   to inspect its channel. From the call, **PBX Diagnostics → SIP** shows
   the same sequence of requests and responses.
4. Use **Delete capture** to erase the data early. The file stops being
   downloadable after 24 hours. The cleanup job removes the data and
   matched SIP messages. Request history expires after 30 days.

This diagnostic covers SIP signaling handled by Asterisk on IPv4, including
the other dialogs active during that interval. Treat addresses and timestamps
as sensitive. The export reconstructs Ethernet/IPv4/UDP frames from time,
addresses, ports, method, response code, CSeq and a fingerprint of Call-ID.
The PBX side is represented by 0.0.0.0 and port 5060 when unspecified.
The UDP display does not indicate the original transport. No credentials,
original SIP URIs, SDP, messages or RTP audio are exported. The capture
cannot diagnose packet loss at the network interface. Use **Call Quality**
for the media counters reported by Asterisk.

The agent controls the PJSIP logger while capturing. It uses up to 4 MiB of
volatile memory and exports up to 1,000 packets. The timer runs on the PBX.
No remote connection is needed to stop. If Odoo is unreachable for delivery,
the capture can be lost. Do not enable another PJSIP logger concurrently.

On startup and after a publication, the agent allows up to 20 seconds for
the first REGISTER before reporting an unregistered provider. An explicit
rejection is reported immediately. Notifications close automatically and
the history remains searchable. **Local time** in a call trace includes
milliseconds in the current user's timezone.
