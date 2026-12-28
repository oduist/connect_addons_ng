# Core Configuration

Core settings are managed in **Connect > Configuration > Settings**.
Provider-specific settings have their own menus: **Connect > Twilio > Configuration >
Settings**, **Connect > FreeSWITCH > Configuration > Settings**, **Connect > Asterisk >
Configuration > Settings**.

## Call history after an upgrade

Upgrade Connect together with the phone integration. Version 4.6.4
initializes **Call started** from the creation timestamp of each existing
call. Allow time for this operation and its index on large databases.
Keep the provider and Odoo clocks synchronized. If an event arrives late,
compare **Date** and **Logged in Odoo** in the call list. Reports use
the start time in the viewer's time zone.

## General Tab

| Setting | Description |
|---------|-------------|
| **Debug Mode** | Enable detailed debug logging. Logs are auto-cleaned daily. |
| **Number Search Operation** | How partner phone numbers are matched: **Equal** (exact) or **Like** (pattern). Exact is faster; pattern handles formatting differences. Extensions and other numbers under seven digits always match exactly. |
| **Proxy Recordings** | When enabled, recording audio is served through Odoo (requires authentication). When disabled, direct URLs to the provider's storage are used. |

## Transcription Tab

Connect uses OpenAI for automatic call transcription and summarization.

| Setting | Description |
|---------|-------------|
| **Transcript Calls** | Automatically transcribe recordings when they are created. |
| **Delete Recording After Transcription** | Delete the Odoo recording and its attachment after transcript and summary are stored on the linked call. Disabled by default. |
| **Transcript Provider** | Currently supports OpenAI. |
| **API Key** | Your OpenAI API key. The saved key is shown as asterisks. Clear the field to remove it. Saving the first key also turns on **Transcript Calls** unless you change that setting in the same save. |
| **Summary Model** | OpenAI model used for call summaries. Defaults to GPT-5.4 mini; GPT-4o remains available. |
| **Register Summary** | Post call summaries to the chatter of the record the call was started from, the call's contact, and records linked by installed bridge modules (lead, ticket, order...). |
| **Summary Prompt** | Custom prompt for call summarization. Default: "Summarise this phone call". |

!!! info "How transcription works"
    1. A call recording is created and added to the transcription queue
    2. The **Connect: transcribe pending recordings** scheduled action runs every two minutes
    3. Audio is sent to OpenAI Whisper API for speech-to-text
    4. The estimated Whisper cost is stored from OpenAI's processed duration
    5. The transcript is sent to the selected summary model with the summary prompt
    6. Shareable transcripts and summaries are saved on the call
    7. If **Delete Recording After Transcription** is enabled, cleanup follows the recording storage policy
    8. If enabled, the summary is posted to the same chatters as the call log
       (see *Calls → Where calls are logged*). Very short transcripts
       (under eight words) are not summarized.

    The scheduled action must be active for automatic processing. Sanitized
    development or staging databases may have scheduled actions disabled. A
    manual transcription removes the recording from the queue. The cron can
    summarize a Telnyx AI transcript when the Insight summary is missing. It
    sends only the transcript text for that job and keeps the recording audio.

    Automatic deletion only applies to recordings linked to a call and only
    after successful transcription and summarization. Failed or unlinked
    recordings are kept. A provider can keep private results on the recording
    while clearing the audio. Configure provider retention separately.

    A failed job displays the processing step and error type. Check media
    access, credentials and service availability before requesting a retry.
    Exception messages can contain private text and are omitted.


## PBX Users

Navigate to **Connect > Users** to create PBX user accounts.

| Field | Description |
|-------|-------------|
| **Odoo User** | Link to an Odoo user account. One PBX user per Odoo user. |
| **Record Calls** | Enable call recording for this user. Default: enabled. |
| **Voicemail Enabled** | Allow callers to leave voicemail when user is unavailable. |
| **Voicemail Prompt** | Custom voicemail greeting (supports Jinja2 templates). |
| **Greeting Message** | Message spoken to the caller before ringing the user. |
| **Language** | TTS language used to speak the greeting and voicemail prompt. Default: English (US). |
| **Voice** | Provider-specific TTS voice name (e.g. `Woman` for Twilio, `Polly.Joanna` for Twilio/Telnyx). Leave empty to use the provider default. |
| **Missed Calls Notify** | Send notifications for missed calls. |
| **Click-to-call Provider** | Which installed telephony module originates calls for this user. Leave empty when only one provider module is installed. |
| **Messaging Provider** | Which installed messaging module sends SMS/WhatsApp for this user. Leave empty when only one messaging module is installed. |
| **Summary Prompt** | Per-user prompt for AI call summaries, taking the place of the system-wide **Summary Prompt** from the Transcription settings. |

Provider-specific fields (Twilio username/SIP domain, per-provider extension
numbers, outgoing caller IDs, endpoints) are added to the user form by the
installed integration modules. Creating a PBX user does not assign an
extension. See [Extensions](#extensions).

## Phone Numbers (DIDs)

Inbound phone numbers belong to the telephony provider: navigate to
**Connect > Twilio > Numbers**, **Connect > FreeSWITCH > Numbers** or **Connect > Asterisk > Numbers**.

| Field | Description |
|-------|-------------|
| **Phone Number** | The DID number (e.g., +1234567890). |
| **Friendly Name** | Human-readable label. |
| **Destination** | Route incoming calls to a **User** or **Call Flow** (Twilio/FreeSWITCH; Asterisk numbers only map a DID to a user for dialplan lookups). |
| **Default** | Mark as the default outgoing number. |

## Outgoing Caller IDs

Outgoing caller IDs also belong to the provider: navigate to
**Connect > Twilio > Outgoing Caller IDs** or **Connect > FreeSWITCH > Outgoing Caller IDs**.

Numbers must start with `+` followed by digits only. Only one caller ID can be marked as default at a time.

The caller ID flagged **Default** is presented on outbound calls for users
who have no per-user **Outgoing Caller ID** assigned. This system-wide
fallback applies to both the Twilio and FreeSWITCH integrations; with no
default set, FreeSWITCH falls back to the user's extension number.

## Extensions

Each provider has its own numbering plan. To give a PBX user or call flow an
extension, open its form, press the extension button of the provider and enter
the number. View extensions in **Connect > Twilio > Extensions** or
**Connect > FreeSWITCH > Extensions**. (The Asterisk integration keeps numbering in your
existing dialplan — the user form only mirrors the extension as plain text.)

## Message Configuration

Navigate to **Connect > Twilio > Messages > Message Configuration** to configure automatic partner creation from incoming messages.

| Field | Description |
|-------|-------------|
| **Number** | Which inbound number triggers auto-creation. |
| **Destination** | Target model (res.partner). |
| **Default Values** | Python dict of default field values for created records. |

## Call Analysis visibility

Call Analysis uses the existing call history permissions. Its menu action
includes unassigned calls, shared contacts and contacts in the selected
companies. This filter uses the contact's current company. It does not
establish ownership for historical calls without a company-specific contact.

### Call dashboard

The dashboard uses standard Connect permissions, selected companies and
the user's time zone. No scheduled refresh or additional database is
required. Comparisons use local dates and the start time of the
conversation. Link employees and set contact countries for the rankings.

### Incomplete call information

A provider may receive the end of a call before it can establish which
party called. The ledger can show a completed call while automatic
contact and document matching, creation and chatter entries are pending.
Check the individual channels before creating a document manually.
