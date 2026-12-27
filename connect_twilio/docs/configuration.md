# Account Configuration

Open **Connect ▸ Twilio ▸ Configuration ▸ Settings** (Connect Administrator
only). This standalone form edits the shared `connect.settings` singleton but
exposes **only** the Twilio fields.

![Twilio API tab with empty credential fields, region, edge and call options](images/settings.png)

*Preview account checks access. Use Import to review local changes and Routing to compare the callbacks for a single resource.*

!!! note "Set the public API URL first"
    Twilio settings live on the shared `connect.settings` record, which also
    holds the core **API URL**. Set it (in **Connect ▸ Configuration ▸
    Settings**) to your public HTTPS Odoo URL, e.g. `https://odoo.example.com`,
    before publishing a route. Use an HTTPS URL without user information,
    a query or a fragment. Preserve the external host and query at the proxy.

## Credentials

Find these in the [Twilio Console](https://console.twilio.com/):

- **Account SID** and **Auth Token** are shown on the Console **dashboard** (home page).
- **API Key SID** and **API Key Secret** are created under **Account → API keys & tokens** (Console **Settings → API keys & auth tokens**). The secret is displayed only once, at creation.

| Field | Description |
|-------|-------------|
| **Account SID** | Twilio Account SID (starts with `AC`). |
| **Auth Token** | Twilio Auth Token. Stored on the `auth_token` field, restricted to the ERP-manager group, shown masked (`****`) to everyone else, and used for webhook signature validation. |
| **API Key SID** | Twilio API Key (starts with `SK`). Required to mint Voice SDK tokens for the web phone. |
| **API Key Secret** | Twilio API Key secret. Restricted and masked like the Auth Token. |

!!! warning "Protected fields"
    `auth_token` and `twilio_api_secret` are never exposed to the
    `connect.group_webhook` identity used by public webhook controllers. The
    display fields (`display_auth_token`, `display_twilio_api_secret`) are
    overwritten with `*` on save; the real values are stored on the underlying
    fields via `sudo()`.

## Region and Edge

| Field | Options | Description |
|-------|---------|-------------|
| **Region** | US East (`us1`), Ireland (`ie1`), Australia (`au1`) | Twilio data-center region. |
| **Edge** | ashburn, umatilla, dublin, frankfurt, sydney, sao-paulo, tokyo, singapore | Nearest Twilio edge for lower media latency. |

Changing the **Region** automatically resets the **Edge** to a sensible default
(`us1 → ashburn`, `ie1 → dublin`, `au1 → sydney`). You can then override it.

For [SMS in Ireland](admin/messaging-services.md#regional-sms), enter a key
pair created in IE1. SMS uses Dublin even if you choose a different Voice
edge. AU1 has no messaging in Connect. Selecting a region here does not
move inbound routes, old messages or existing credentials.

## Options

| Field | Default | Description |
|-------|---------|-------------|
| **Auto-sync managed changes** | Off | Publish edits to managed TwiML apps, verified caller ID names and SIP passwords. Upgrades keep the existing choice. |
| **Fetch Call Prices** | Off | Retrieve the connection cost of each verified Twilio leg after it ends. See [Maintenance](maintenance.md#scheduled-jobs) for retries and limits. |
| **Verify Twilio Requests** | On | On the Webhooks tab, keep account and signature checks enabled. |

## Syncing the Twilio account

**Preview account** checks the first page of up to seven resources. A result of
**50+** means more pages are available. An unavailable resource does not
hide the other counts. Calls unavailable in this region are marked as
skipped. A full import in IE1 or AU1 includes numbers with their DID caller
IDs and skips verified external caller IDs, WhatsApp and Content. This check
creates no records or webhooks.

Except for IE1 SMS, REST prefers the Auth Token, then the API key pair
and Account SID. Playback of protected recordings follows the same order.
WhatsApp sender import and routing require the account
Auth Token because sender responses omit the account SID. With a key
pair alone choose another import scope. Configure [webhook verification](webhooks-security.md#signature-validation)
separately. Browser phones still require an API key pair.

### Import into Odoo

1. Open **Twilio → Configuration → Settings → Import** and select numbers with their DID
   caller IDs, external verified caller IDs, WhatsApp senders, templates
   or all four. Click **Preview import**. The report appears below the
   controls. **Review sender import** on a WhatsApp sender opens the same
   tab with the sender scope selected.
2. Review **Add** and **Update**. **Keep local** means an object was absent
   from the remote list. Check conflicts and ignored records separately.
   Connect keeps your routes, local labels, defaults and template text.
3. Click **Import into Odoo** within 15 minutes using the same login. The
   button appears only when there are changes. Connect repeats the reads
   and applies the whole reviewed set in one database transaction.

Each catalog supports up to 20 pages of 50 objects. A failed page,
a changed result or an expired review stops the import. Preview again.
The last review replaces the previous one on the settings record.
If you preview a different set of changes in a second tab, the first tab
can no longer apply its earlier review.
No import publishes URLs, creates credentials or deletes resources.

### Publish a route

1. Save a private copy of the present route in the Twilio Console for
   rollback. Compare shows just the old hostname to protect private URLs.
2. In **Routing**, select one number, SIP domain or WhatsApp sender and
   the change. Use **Compare route**. A region switch, voice callback,
   SMS callback or WhatsApp voice application is a separate operation.
3. Verify the proposed URL and active account. With verified callbacks
   configured, enable **Allow routing changes in Twilio** and click
   **Apply route in Twilio** within 15 minutes. A fresh comparison
   checks that the reviewed values still match.
4. Compare again after publication, especially after a timeout. Turn the
   switch off. A change in the Twilio Console is required to restore the
   previous route. Rolling back Odoo alone cannot restore it.

Connect leaves an existing fallback unchanged when no fallback is set in
Odoo. It refuses to replace a trunk or an application already controlling
the selected number. SMS callbacks need an SMS-capable number in US1 or IE1. Changing where
Twilio processes SMS is a [separate reviewed change](admin/messaging-services.md#move-an-sms-sender).
TwiML applications and SIP domains have their own link and creation actions.

## Account balance

As a Connect administrator, click **GET TWILIO BALANCE** to see the amount
and currency returned for this account. Switching account or region clears
the displayed amount. A missing balance resource shows *Balance API not
available for this account*. Check credentials and retry later for other
errors.

The softphone checks the active company and the account bound to the
channel before controlling a recording or transferring the call. After a
failed recording lookup, verify the live recording in Twilio. The phone
does not send a stop request when it cannot identify the recording safely.

## Voice controls and answering machine detection

Open **Twilio → Configuration → Settings → Twilio API → Calls**. Automatic reconciliation
and answering machine detection are off by default. Keep request verification
enabled and configure the selected webhook credentials. REST
access via an API key alone cannot verify incoming requests.

**Answering machine detection** applies to the external customer number
dialled from the browser, SIP or click-to-call. It skips the operator's
device, internal calls, mobile fallback and WhatsApp. Choose **Identify who
answered** for an early classification or **Detect the end of the greeting**
to wait for a beep, silence or another end signal. Timeout is 3–60 seconds
(default 30). Twilio may charge for detection. The result appears on the
call without changing the route. Connect does not accept detection without
request verification, and verification cannot be switched off while
detection is on. If the selected webhook credentials are missing at call
time, the call is placed without detection and a warning is logged.
See [Twilio Number](https://www.twilio.com/docs/voice/twiml/number).
