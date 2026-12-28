# Account setup

## Prerequisites

- Install the `telnyx` and `PyNaCl` Python packages in Odoo's environment.
  The webhook verifier imports `nacl` from PyNaCl.
- A Telnyx account ([telnyx.com](https://telnyx.com))
- An API key — Telnyx Portal ([portal.telnyx.com](https://portal.telnyx.com/)) → **Account → API Keys**
- The account **Public Key** (same page) — used to verify webhook signatures
- The **TeXML Account SID** — filled in automatically by the account sync; you
  only need it by hand if the sync cannot reach the API
- At least one Telnyx phone number
- An **Outbound Voice Profile** (Voice > Outbound Voice Profiles) if you plan to place PSTN calls

## Account Configuration

Open **Connect > Telnyx > Configuration > Settings** and save the API key
and public key. Clearing **API Key** and saving removes the stored credential.
To disable the key on the provider account, revoke it in the Telnyx portal.

### Credentials

| Field | Description |
|-------|-------------|
| **API Key** | Your Telnyx v2 API key. Masked for non-managers. |
| **Public Key** | The Ed25519 public key from the Telnyx Portal (**Account → API Keys**). Not secret; required to verify webhook signatures. |
| **Account SID** | The TeXML Account SID (your Telnyx account ID). Required for click-to-call and filled in by the account sync. |

### Change Telnyx Account

Open **Change Telnyx Account** and enter the new API and public keys.
**Test Connection** verifies the account, checks the public key format and
shows the phone numbers, applications and routes. Check the database and
webhook addresses before authorizing the sync. The review expires after
five minutes. The next signed webhook verifies the public key.

For a key rotation, **Update Keys and Sync** keeps the routing setup. For a
different account or stale settings with no matching numbers or applications,
review the counts and check **Are you sure?** before **Switch and Sync**.
This clears old routing and credentials in Odoo and leaves the old Telnyx
account untouched. Odoo keeps calls, messages, voicemails, summaries and
saved audio. Audio stored only on the old account stops playing in Odoo.
Reauthorization turns off automatic sync and paid operations.
If document verification is required, it stays required. After
reauthorization, select the Verify profile again and check the delivery
channel before resuming verification.

Before switching, finish or cancel open number orders, disconnect active
assistant messaging profiles and resolve active tests or rollouts. Scheduled
call records, Telnyx Calendar appointment history and published flows
prevent a reset because they require the
original configuration. Keep a backup of assistant knowledge and tests.
A confirmed reset removes them along with assistant messaging profiles,
clears queue and ring group fallback routes and retires additional phones
and invitations locally. Revoke old phone credentials separately in Telnyx.
Completed order history stays in Odoo. A partial order stops blocking the
switch once no further check is scheduled. Switching clears local number
locks for successful purchases. Temporary reservations expire as usual.

Assistants reuse the **Number Calls** application and its outbound profile.
**Review and sync account** restores a missing application even on accounts
without numbers. This avoids a second profile request (Telnyx error 10039).

### Outbound destinations

Telnyx only places calls to the countries whitelisted on the account's
**outbound voice profile**, and a new profile ships allowing `US, CA` only.
A call to any other country is rejected by Telnyx *before* it reaches Odoo,
so a perfectly registered phone simply fails to dial.

The **Outbound Destinations** field on the settings form holds that list as
comma-separated ISO country codes (`PL, DE, US`); saving it writes straight
onto the profile. An empty value allows every destination. The account sync
reads the current list back and warns when a country of one of your own
numbers is missing from it.

### Options

| Field | Description |
|-------|-------------|
| **System Voice Language** | Language filter for the system voice catalog. Default: English (United States). |
| **System Voice Provider** | Provider filter for the system voice catalog. Default: Amazon Web Services. |
| **System Voice** | Default TeXML `<Say>` voice, selected from voices matching the language and provider. Search by voice name, gender, or Telnyx ID. User and callflow voice overrides still win. Default: Joanna (`Polly.Joanna`). |
| **Sync carrier changes on save** | Opt in to automatic carrier updates from supported forms on an authorized installation. Leave it off when sharing a test account. |
| **Verify Telnyx Requests** | Validate the `telnyx-signature-ed25519` header on incoming webhooks. Recommended for production. |
| **Fetch Call Prices** | Retrieve call cost from Telnyx detail records after each call completes (best effort). |

The voice catalog comes from Telnyx `GET /v2/text-to-speech/voices`, so it can
include Telnyx voices, supported third-party providers, and cloned voices
available to the account. Select a language and provider first; **System
Voice** then searches only that matching subset and displays readable voice
names with gender and the underlying Telnyx ID. The speaker button next to the
field plays a sample of the selected voice, including Telnyx Ultra. If
playback fails, check the warning and the site's audio permissions.
Click **REFRESH VOICES** after
adding a voice in Voice Design Lab. The normal **SYNC TELNYX ACCOUNT** action
refreshes the same catalog. If the catalog cannot be fetched, the current
selection and the basic TeXML voices remain available.

AI assistants use the same catalog without the basic TeXML voices (`man`,
`woman`, `alice`), which only exist for `<Say>` and cannot drive an assistant.

### Sync

On upgrade from the previous automatic sync default, an installation
without a reviewed binding starts with **Sync carrier changes on save**
off. Existing credentials, application IDs and routing choices stay in
place. Review the installation before opting back into automatic updates.

Click **Review and sync account**. The first screen lists current and
proposed voice and messaging assignments, application URLs and the target
database. Check shared webhooks before continuing. **Authorize database**
only saves the local binding. **Apply sync** is a separate confirmation.
The review expires after five minutes and is checked again on submission.
Sync updates the exact messaging profile in the review. If it disappears,
start a new review even if another profile has the same name.
If the messaging webhook already matches, sync leaves it alone. When changing
the URL, Connect keeps the profile's existing SMS destinations. If Telnyx
requires a list and none is available, set the allowed countries on that
messaging profile in Telnyx, then review and sync again.
If a TeXML application with the same name already sends calls to another
address, sync stops and names that address. Rename the application in one of
the two databases and sync again. An application at this address is reused.
Connect checks the full list of numbers again when importing routes and
outgoing caller IDs. Missing pages, duplicate numbers or changes since
review stop the import. Check the current assignments and open a fresh
review before retrying.
If an assignment changed in Mission Control while sync was running, Odoo
stops before updating numbers. Review the current routes again. Earlier
changes to other resources may already have reached Telnyx.

If the carrier does not confirm SMS support, sync keeps the existing
messaging profile. A missing routing application does not mean the SIP
connection is missing. Check the application before replacing a connection.
When removing a domain, check linked phones on archived users too.

Custom TeXML applications receive the submitted form fields. Keep caller
details out of the callback URL. A callback for a removed application or
Dial flow ends the call silently. TeXML responses use `application/xml`.

Repeat authorization after a move, a database rename, an API key rotation
or a public Connect URL change. Verify the configured account SID before
switching accounts. Keep copies neutralized. A neutralized installation
cannot provision resources. A byte-identical copy with unchanged database
name, UUID, credentials and URL must be neutralized before startup.

Mark DIDs as **Ignored** to keep their existing assignments. This does not
isolate a shared application webhook. Missing numbers are archived with
their configuration. Changing an employee, schedule or other local routing
destination does not initiate a carrier update.

The confirmed sync imports and configures the following resources.

- TeXML applications (created for each Odoo TeXML app)
- SIP domains (credential connections + the routing TeXML app subdomain)
- Phone numbers (attached to the **Number Calls** application and, when the
  number supports SMS, to the messaging profile)
- Outgoing caller IDs (numbers owned in the account)

If **Number Calls** or its identifier is missing on an authorized deployment,
the next regular click-to-call can recreate the application and save its ID.
The employee keeps read-only TeXML access. Provision **Number Calls** before
enabling WhatsApp voice.

A number without SMS capability cannot join the messaging profile; the sync
logs that and continues, since the number still works for voice.

The sync also creates the **Odoo Connect** messaging profile with the
webhook URL pointing at your Odoo instance.

If an optional WhatsApp/RCS resource or an Odoo AI Assistant cannot be
synchronized, Odoo shows a persistent warning. The warning remains visible
until it is dismissed so the API error can be reviewed and corrected.

Only a Connect administrator can sync messaging catalogs or submit WhatsApp
templates for approval. Connect checks all pages of each catalog before
changing local entries. If a page is missing or inconsistent, that catalog
keeps its previous data. A confirmed empty catalog can remove old mirrors.
**Do not sync** protects a sender from updates and removal. Profile edits
on that sender stay in Odoo even when automatic sync is enabled. A partial
profile response leaves omitted fields unchanged. Local template drafts
remain available. Review the warning and retry the affected
catalog once Telnyx returns the complete list.

Account sync refreshes allowed voice destinations without changing them.
Connect administrators can restore the built-in Number Calls application.
Keep employee voice assistants separate from customer messaging profiles.
Review any paused incoming WhatsApp route after a sender disappears.
