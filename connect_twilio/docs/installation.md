# Installation

## 1. Install the Python dependency

The module declares `twilio` as an external Python dependency. Install it in the
same environment that runs Odoo:

```bash
pip install 'twilio>=9.14.1,<10'
```

If the package is missing, Odoo will refuse to install `connect_twilio` and
report the unmet dependency.

## 2. Install the module

`connect_twilio` depends only on the core `connect` module:

```
connect_twilio
  depends: ['connect']
  python:  ['twilio']
```

Install it from **Apps** (search for *Oduist Connect Twilio*) or with the
command line:

```bash
odoo -d <database> -i connect_twilio
```

## 3. Check the installation

1. As a Connect administrator, open **Connect → Twilio → Configuration →
   Settings**. Set the public HTTPS address in the core Connect settings
   and follow [Account configuration](configuration.md).
2. Open **Connect → Twilio**. Check **Numbers**, **Call Queues** and
   **Messages**. Configure just the routes you need. The same menu contains
   **Voice Insights**, **Live voice**, reporting and export tools.
3. Review the [scheduled jobs](maintenance.md#scheduled-jobs) for calls,
   message receipts, media, events and cleanup. Enable optional account
   operations individually.
4. To read these pages in Odoo, install `connect_book` and open
   **Connect → Documentation → Twilio**. The user guide is available to
   Connect users. Administrators can also open the admin guide.

The module adds the browser phone, fields on the shared Connect records
and the `voice_call_request` WhatsApp template. Set up a
[phone](users-and-sip.md) or [messaging](messaging.md) before first use.

## 4. Co-installation with other providers

Twilio can run side-by-side with the other Connect providers (FreeSWITCH,
Telnyx, Asterisk, etc.) in one database. In a multi-provider database:

- Per-user **click-to-call provider** (`originate_provider`) selects which module
  places outbound calls.
- Per-user **message provider** (`message_provider`) selects which module sends
  messages. When Twilio and Telnyx are both installed, set this before
  composing messages. The sender list stays empty until you choose.
- The Twilio **web phone** is enabled by default *only* when Twilio is the sole
  installed telephony module. With several providers installed you enable it
  explicitly per user (see [Users, SIP & Web Phone](users-and-sip.md)).

When upgrading an existing database, upgrade Connect and the installed
providers together. The upgrade also sets database defaults for required
Twilio timing, priority, edge and region fields. This lets Odoo load users
and settings before all providers are available. Current devices, region
choices and ringing times stay unchanged.

## Choose the Odoo series

Use the branch matching your Odoo installation (18.0, 19.0 or 20.0).
The leading part of the module version identifies the Odoo series.
The screenshots in this guide use Odoo 19.
