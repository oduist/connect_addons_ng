# Set up Connect

Start with one provider, one Odoo user and one test call.
Install the core module (`connect`) for call history and a provider module
for your phone service. You can add other providers later.

## Choose a provider

Use your provider’s guide to check the account and equipment you need.

| Your setup | Provider guides |
| --- | --- |
| Cloud calling and messaging | [Telnyx](../../Telnyx/admin/telnyx-setup.md), [Twilio](../../Twilio/configuration.md), [Infobip](../../Infobip/admin/infobip-setup.md), [Vonage](../../Vonage/admin/vonage-setup.md) |
| Calls through your desk phone or mobile | [8x8](../../8x8/admin/8x8-setup.md), [Bird](../../Bird/admin/bird-setup.md) |
| An existing phone system | [Asterisk](../../Asterisk/admin/asterisk-setup.md), [3CX](../../3CX/admin/3cx-setup.md) |
| Self-hosted telephony or video | [FreeSWITCH](../../FreeSWITCH/admin/freeswitch-setup.md), [LiveKit](../../LiveKit/admin/livekit-setup.md) |

## Installing the modules

### On your server

Skip this step if your hosting provider has already added the modules to **Apps**.

Use the release matching your Odoo installation. Add the directory containing
`connect` and your provider module to Odoo’s `addons_path`. For example,
Telnyx needs both `connect` and `connect_telnyx`.

Install the core packages in the Python environment that runs Odoo.

```bash
python3 -m pip install phonenumbers jinja2 httpx openai PyJWT
```

For Telnyx, also run the following command.

```bash
python3 -m pip install telnyx PyNaCl
```

For Twilio, Vonage or LiveKit, install `twilio`, `vonage` or `livekit-api`
respectively. Restart Odoo after installing the packages.

### In Odoo

1. Open **Apps**. If the modules are missing, enable developer mode and run **Update Apps List**.
2. Clear the **Apps** filter and search for **Oduist Connect**. Install the core and the integration for your provider, such as **Oduist Connect Telnyx**.
3. Open **Connect** as a Connect administrator. Follow the guide for your provider to connect your account or PBX and configure an outbound number or route.

## Set up a user

1. Open **Connect → Users**. Select the existing entry for your test user or create one and set **Odoo User**.
2. Complete the provider settings on that record. Assign the extension, device or callback number required by your provider.
3. If you have several calling providers, set **Click-to-call Provider**. With only one, you can leave it blank.
4. Save the user and have them reload Odoo.

## Verify the setup

Ask the test user to [call a colleague from Contacts](../user/getting-started.md).
Confirm that both people can hear each other and that the call appears in
**Connect → Calls → Calls** after hangup.

For incoming calls, route a company number to the test user in your provider
settings. Call it from an outside phone and confirm that the intended device rings.

If outbound calls work but incoming calls do not, check the destination of the
company number and the provider’s inbound routing. If calls connect but the
history stays empty, check how the provider sends call events to Odoo.

## Add optional modules

- Install **Oduist Connect Book** (`connect_book`) to read guides inside **Connect → Documentation**.
- To link calls to leads, tickets or orders, see [Calls and business records](../user/business-records.md).
- For shared settings such as transcription, see [Core configuration](core-setup.md).
