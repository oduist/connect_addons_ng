# Bird Integration

The `connect_bird` module connects Odoo to [Bird.com](https://bird.com)
(formerly MessageBird): SMS and WhatsApp messaging (including approved
WhatsApp templates), a call ledger fed by Bird voice events, click-to-call
and call recordings.

## How it works

Odoo talks to the Bird developer platform REST API
(`https://<region>.platform.bird.com/v1`) with an access key
(`bk_<region>_...`); the workspace and region are encoded in the key.
Bird pushes messaging and voice events back to Odoo through **one webhook
endpoint** (`/bird/webhook`), signed per the Standard Webhooks
specification with a secret that Bird issues when the endpoint is
registered.

Click-to-call is a **two-leg callback**: Bird first dials the agent's own
phone number, and once the agent answers, connects the call to the
destination. Bird provides no browser SDK, so there is no web phone — an
agent needs a real phone number (mobile or landline).

Inbound call *routing* (IVRs, queues) stays on the Bird side; Odoo records
the resulting calls in the shared Connect ledger.

## 1. Install the module

Install `connect_bird` like any Odoo addon.

## 2. Create a Bird access key

In Bird, open **User Settings → Security → Access Keys → Add new access
key** (bottom-left menu; Application Developer role) and create an access
key (`bk_...`) with scopes for **sms**, **whatsapp**, **voice**,
**numbers** and **webhooks**, plus read access to **sms_management** and
**whatsapp_management** for the templates and WhatsApp numbers. A key without these scopes authenticates
but receives `403` on the respective endpoints. The full key is shown
only once, at creation.

## 3. Configure Connect → Bird → Configuration → Settings

| Setting | Meaning |
|---------|---------|
| Access Key | The `bk_...` key from step 2 (stored masked) |
| SMS Category | Content classification sent with outgoing SMS (default `transactional`) |
| Agent Ring Timeout | How long Bird rings the agent phone on click-to-call, 5 to 120 seconds |

As a Connect administrator, click **SYNC BIRD ACCOUNT** to import numbers
and SMS and WhatsApp templates. If any collection fails, Odoo shows
**Bird Sync Incomplete** and preserves that collection. Check the key's
scopes and the Odoo log, then sync again. Successful collections still
update.

Clearing the masked access key or webhook signing key also removes its
stored value from Odoo. Rotate or revoke the key in Bird separately.

Mark a number as *Default* if you have several.

WhatsApp senders come from the WhatsApp numbers connected in Bird. A number
that disappeared from Bird is removed from Odoo. If a *Message
Configuration* still uses it, Odoo keeps it with the status `removed` and
no longer offers it as a sender.

After upgrading the module, click **SYNC BIRD ACCOUNT** once: earlier
versions stored templates without their text and variables.

## 4. Set up webhooks

Click **SETUP WEBHOOKS**. Odoo registers one webhook endpoint pointing to
`<your Odoo URL>/bird/webhook` and stores the signing secret Bird returns
(it is issued exactly once). The registered endpoint is listed under
*Bird → Configuration → Webhook Endpoints*.

Click the button again when events stop arriving: Bird pauses an endpoint
that keeps failing, and the setup resumes it.

If the access key lacks the webhooks scope (403), register the endpoint
manually in the Bird dashboard with the same URL and paste the `whsec_`
secret into the *Webhook Signing Key* field on the *Development* tab.

After upgrading the module, click **SETUP WEBHOOKS** again. Earlier versions
subscribed only to SMS delivery events. Odoo adds the missing ones to the
existing endpoint, so that inbound messages, WhatsApp statuses and calls
arrive.

Delivery statuses are also checked by the scheduled action "Connect Bird:
Poll Message Status" (every 5 minutes), which covers events that did not
arrive.

Requirements:

- The Odoo **API URL** (Connect → Configuration → Settings) must be a
  public HTTPS URL reachable by Bird.
- Signature verification is on by default; the timestamp tolerance and a
  development-only bypass live on the *Development* tab of the Bird
  settings (visible with developer mode). If the secret is ever lost,
  rotate it on the Bird side and update the *Webhook Signing Key* field.

## 5. Configure users

On each Connect user (Connect → Users):

| Field | Meaning |
|-------|---------|
| Bird Agent Phone | E.164 number Bird dials first on click-to-call; rendered with the standard phone control |
| Bird Voice Number | Caller ID for click-to-call (default number when empty) |
| Bird Message Number | Default sender for outgoing messages |
| Click-to-call Provider | Set to *Bird* when several telephony modules are installed |
| Messaging Provider | Set to *Bird* when several messaging modules are installed |

## 6. Message routing (optional)

*Bird → Configuration → Message Configuration* maps a Bird number to a
destination model for inbound messages from unknown senders (default:
create a partner). `default_values` is a Python dict literal merged into
the created record. A new partner's history includes the first message.
Replies follow a prior conversation only when the Bird channel and both
phone numbers match. When several contacts share a number, a reply belongs
to the contact your last message was sent to.

## Recordings

Odoo imports the recordings that Bird makes, for example in a voice
sequence with a recording step. Bird offers no recording option for calls
placed with click-to-call, so *Record Calls* on the Connect user has no
effect with Bird. A scheduled action ("Connect Bird: Fetch Call
Recordings", every 2 minutes) downloads finished recordings into the
Connect ledger — download links are short-lived, so the audio is stored
as an Odoo attachment. If only some recordings are ready, Odoo retries
the remaining downloads for up to ten rounds. The agent who answered an
inbound call can access its recordings. Transcription then works exactly like for any
other provider (OpenAI key in core Connect settings).

## Troubleshooting

- **401 in Bird webhook delivery logs** — signing secret mismatch: clear
  the *Webhook Signing Key* field, save and click **SETUP WEBHOOKS**. Odoo
  requests a new secret for the same endpoint. If the endpoint was deleted in
  Bird, delete it under *Webhook Endpoints* first.
- **403 from the Bird API** — the access key lacks the scope for that
  product (sms/whatsapp/voice/numbers/webhooks): recreate the key with
  the full scope list.
- **WhatsApp message fails immediately** — check the sender's WhatsApp
  capability and sync the approved template and language again.
- **Click-to-call asks for a country code** — the number is national and
  neither the contact nor your company has a country. Set one, or enter the
  number with its country code.
- **Click-to-call error about the agent phone** — set *Bird Agent Phone*
  on the Connect user.
- Enable *Debug Mode* in core Connect settings to log the path and response
  status of every Bird API request into the Debug Log. Error messages from
  Bird are in the Odoo log.
