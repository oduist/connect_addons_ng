# Voice announcements

Use **Connect → Asterisk → Oduist PBX → Announcements** to place
prerecorded service calls to recipients who explicitly opted in.
Only Connect administrators can open this section. The feature starts
disabled. Installing or publishing the module places no calls.

## Prepare the prompt and route

1. Record a message up to three minutes long. Identify the caller and
   explain how to press **1** to acknowledge or **9** to opt out. Put
   the instructions near the beginning. Upload it under **Sound Files**.
2. Select an outgoing rule under **Call Routes**. Set an explicit
   prefix, a fixed length of 7–15 digits and an E.164 caller ID authorized
   by the provider. Keep the destination digits intact. You may strip
   the leading plus. Leave **Prepend** and **Backup provider** empty.
3. Set **Announcement prompt** and publish the configuration. Wait
   for the PBX to acknowledge the revision. The selected rule must be
   the first matching outbound rule for every recipient. Check the
   order with **Routing Map**. Other calls keep using the normal dialplan.

## Register consent

In **Recipient Consent**, enter one contact per E.164 number. Record
the date, source and scope of permission and choose **Confirm opt-in**.
Only include numbers covered by that permission. Check the applicable
rules for your own service and recipients before placing calls.

Use **Do not call** to exclude a number. This applies to every voice
announcement in the database, including queued calls. A recipient can
also press **9** during the prompt or during the five seconds after it.
Suppression is permanent in this register. Ordinary person-to-person
calls are unaffected.

## Review and start

1. Create a **Voice Announcement**. Select the route and recipients.
   Verify the prompt instructions. Choose **Prepare for review**.
   This locks the recipient list and prepares a delivery log.
2. Check the revision, caller ID, destinations, local time at the
   recipients and expected charges. **Start calls** requires a
   separate confirmation. One campaign can run at a time.
3. Use **Refresh** to monitor results. The delivery log shows dispatch,
   answer and finish times to the second. While idle, the PBX places at
   most one attempt at a time, at least 30 seconds apart. The PBX also
   enforces the delay locally when the server clock changes. A sending
   window lasts 15 minutes. **Pause** keeps pending entries.
   **Cancel campaign** skips them. An attempt already dispatched may
   finish in either case. No entry is dialed again automatically.

![Draft office hours announcement with one recipient and the prompt confirmation still unchecked](images/pbx/announcement.png)

## Read the delivery log

**Acknowledged** means key 1 was received. **Prompt ended** only means
the prompt finished without a reply. This can include voicemail.
**Opted out** records the refusal. **Interrupted**, **No answer** and
**Failed** are separate from an acknowledgement. **Unconfirmed** means
the delivery result is uncertain. Check the provider records before
making another decision about that number. The delivery log is
restricted to administrators and separate from employee call history.

If time runs out or the agent restarts, check the remaining recipients
and start another window manually. After a new publication cancel the
old campaign and prepare a fresh one for any remaining recipients.
After restoring a backup, reconcile all opt-outs and delivered numbers
since the backup before preparing new announcements.
