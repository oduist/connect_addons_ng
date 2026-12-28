# Vonage Integration

The `connect_vonage` module connects Odoo to the Vonage (ex-Nexmo)
platform: inbound/outbound calls with NCCO call control, a browser web
phone based on the Vonage Client SDK, SMS through the Messages API and
call recordings with AI transcription.

## Prerequisites

- An Odoo instance reachable over **public HTTPS** (Vonage webhooks and
  the signed-callback JWTs require it). Verify `connect.api_url` in
  System Parameters before syncing.
- A Vonage API account with an API key and secret
  ([dashboard.vonage.com](https://dashboard.vonage.com/)).
- The `vonage` Python package installed in the Odoo environment
  (`pip install vonage`).

## Configuration

1. Install the `connect_vonage` module (requires `connect`).
2. Open **Connect → Vonage → Settings** and fill in:
   - **API Key** and **API Secret** — from the Vonage Dashboard →
     **Settings** (API keys section; expand your username in the left
     sidebar → Settings). The API secret is shown only at creation.
   - **Signature Secret** — from the same Dashboard → **Settings** page
     (*Signature secret*). It authenticates incoming webhooks (signed
     callbacks).
   - **Region** — optional voice region for the application.
3. Click **SYNC VONAGE ACCOUNT**. The sync:
   - creates a Vonage **Application** with voice, messages (v1) and RTC
     capabilities, `signed_callbacks` enabled and all webhook URLs
     pointing to your Odoo instance, and stores the application ID and
     its private key;
   - creates a Vonage **User** for every Connect user with a username;
   - imports your **numbers** and links them to the application;
   - seeds **outgoing caller IDs** from the imported numbers.

   Synchronizing again keeps the names you gave the caller IDs and the ones
   you added with the type **CallerID**. If the default caller ID was removed
   from your Vonage account, another imported number becomes the default.

!!! warning "Application private key"
    Vonage returns the application private key **only when the
    application is created**. The sync stores it automatically. If you
    want to reuse an existing application instead, fill in its ID and
    paste its private key manually before syncing.

Clear a secret field and save to remove the stored value. Synchronization
keeps the name, privacy, VBC and Verify settings of an application you reuse,
and replaces its voice, messages and RTC settings.

To re-point webhooks after a domain change, fix `connect.api_url` and
run the sync again.

## Users and the web phone

Select **Oduist** in the idle phone header to open the product card.
If **Documentation** is available, select it to hide the phone and
open the Connect guides.

Each Connect user needs an alphanumeric **Vonage Username**. The web phone
(systray icon) logs into the Vonage Client SDK with a JWT minted by
Odoo; enable/disable it per user with **Enabled** under **Web Phone** on
the user's Vonage tab. Calls to the user ring the browser via the
application (`app`) endpoint for 1 to 120 seconds. With automatic
synchronization on, adding a username to an existing user also creates the
Vonage user.

The web phone reconnects after a network outage. It needs microphone
access to place or answer calls. Enter external numbers with the country
code. A number that starts with 0 uses the country of your company.
Forwarding and transfer are not available in the Vonage web phone.

For click-to-call, a number without a country code uses the country of the
contact, then of your company. If neither has a country, enter the number
with its country code.

When several messaging providers are installed, choose **Vonage** as the
user's messaging provider for new SMS. Reopen any drafts after a change.
If another provider identifies a failed message as its own, switch back
to that provider before using **Retry**. On a Vonage receipt, **Message ID**
contains the Vonage message UUID. Other providers use their own identifiers
in the same field.

## Numbers and routing

Imported numbers appear under **Connect → Vonage → Numbers**. Set each number's
**Destination**: a user, a call flow (IVR) or an **NCCO** application
(Connect → Vonage → NCCO — static JSON, jinja2-templated JSON, Python
or `model.method`). Enter a number added by hand with a plus and the country
code, such as `+15551234567`.

On Odoo 15, Python apps that call another extension, call flow or NCCO app use
its `_render()` method. The former `render()` name is no longer available.

A call flow waits 1 to 600 seconds for keypad input. Other values are
adjusted to this range.
Set a default outgoing caller ID to choose the number shown for withheld
and internal callers. Without one, Vonage picks a number of the application.

## Recordings and voicemail

Vonage recording files require JWT authentication, so recordings are
downloaded by Odoo (a 2-minute cron retries failures) and stored as
attachments; transcription runs after the download. Voicemail messages
are stored as recordings with source `voicemail`.

## Known limitations

- Ring groups ring users **sequentially** (Vonage NCCO `connect` takes
  a single endpoint).
- WhatsApp/MMS sending, call transfer and simultaneous ring are not
  available yet (see ADR-149).

If resource synchronization fails after application creation, the application
ID and key remain saved. Correct the reported problem and run synchronization
again. Empty IVR input follows the configured fallback. Rejected and
undeliverable SMS appear as failed and can be retried.
