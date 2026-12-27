# Live voice during an active call

Use **Twilio → Live voice → Profiles** in US1. If your agents need to
confirm names or order numbers during a call, choose **Live captions**.
Twilio performs speech recognition and posts text to Odoo over HTTPS.
Your usual voice route continues. This does not require a separate
audio server or enable automatic post-call summaries.

## Configure a profile

1. Set the public HTTPS address for Connect and enable signature checks
   with the selected Twilio credentials. Preserve form parameters and
   the original public URL at your proxy. Do not log request bodies.
2. Review charges, permitted uses, safeguards and how agents will obtain
   the required consent. Identify the review in **Audio and cost approval
   reference**. Do not put personal information or secrets in this field.
3. Pick the owning company and authorized Connect agents. Only a listed
   participant on an active call can start processing. A company can
   enable one profile per account. Disable it before changing it.
4. Choose tracks relative to the primary Twilio call leg. For captions,
   verify the language, provider and speech model combination in
   [Twilio real-time transcription](https://www.twilio.com/docs/voice/twiml/transcription).
   Use product names as phrase hints. For a multilingual call check
   whether your provider supports `multi`. Interim text may change.
5. Enable the profile, then enable **Allow live voice processing** in
   **Twilio → Configuration → Settings → Live voice**. A change of account or region turns
   off new starts. Stop active sessions before changing credentials.

![Live captions profile with track, language, authorized agents and approval reference](../images/live-captions-profile.png)

*Start with Live captions to read speech in the call card. This option needs no separate audio receiver.*

## Optional audio recipients

- [One-way Media Streams](https://www.twilio.com/docs/voice/api/stream-resource)
  forwards audio to an existing public `wss://` receiver on port 443.
  Configure signature validation on the receiver. Use a URL without user
  information, query parameters or fragments. Odoo does not receive
  audio or send sound back to the caller.
- [SIPREC](https://www.twilio.com/docs/voice/api/siprec) sends audio to
  the installed connector identified by its exact name in Twilio.
- Both accept optional JSON parameters such as `{"team":"support"}`.
  Each entry must have a unique name and a text value, with a combined
  length below 500 characters. Never use these for credentials,
  personal information or payment details.

## Follow an active call

The form shows live controls for an assigned participant on an
active, unambiguous primary call with an owning company. Rooms and
paused recordings are excluded. Starting requires a fresh check
of the call and, for an answering agent, a check of the associated
leg. Twilio can impose additional limits on active tracks.

Open **Twilio → Live voice → Sessions** to review states or stop an
active session. **Failed** means that nothing is running. Check the
profile and Twilio's error log before another start. If the start is unconfirmed, check Twilio and stop by
the reserved name before attempting another start. If Twilio does not show
the session, you can close it two minutes after the start. Do not retry a
provider request by hand. A provider failure leaves the voice call in
place. Stop live processing explicitly before a handoff or a sensitive
part of the conversation.

The form shows up to eight recent phrases. Phrases disappear after
two minutes and Odoo runs cleanup every minute. Stopping or ending the
call clears the buffer. This short-lived database field can still occur
in database backups. Review the separate retention policy of Twilio
and any external recipient.
