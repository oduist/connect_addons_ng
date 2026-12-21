# Installation

## Requirements

- Odoo 17.0, 18.0, or 19.0
- Python packages: `phonenumbers`, `jinja2`, `httpx`, `openai`, `PyJWT`
- A telephony provider such as Telnyx, Twilio, FreeSWITCH or Asterisk. Several providers can share an Odoo database.

### Provider-specific requirements

=== "Telnyx"

    - For the assistant and its optional bridges, use the matching Odoo 18 or 19 branch.
    - Install the Python packages `telnyx` and `PyNaCl`.
    - For live calls, prepare public HTTPS, a Telnyx API key and the account public key for webhook signatures.
    - Use an authorized number and check the outbound voice profile before calling.

=== "Twilio"

    - Python package: `twilio`
    - Twilio account with Account SID, Auth Token, and API Key/Secret
    - At least one Twilio phone number

=== "FreeSWITCH"

    - FreeSWITCH server (Docker deployment provided)
    - SIP trunk provider (for PSTN calls)
    - Open ports: WSS (48082/tcp), RTP media (16000-17000/udp)

## Installing the Modules

1. Place the module directories in your Odoo addons path:
    - `connect` (required)
    - The selected integration, such as `connect_telnyx`, `connect_twilio`, `connect_freeswitch` or `connect_asterisk`

2. Install Python dependencies:

    ```bash
    pip install phonenumbers jinja2 httpx openai PyJWT
    # For Telnyx
    python3 -m pip install telnyx PyNaCl
    # For Twilio:
    pip install twilio
    ```

3. Update the Odoo module list: **Settings > Apps > Update Apps List**

4. Search for "Oduist Connect" in the Apps menu and install it

5. Install the integration module(s):
    - **Oduist Connect Telnyx** for Telnyx
    - **Oduist Connect Twilio** for Twilio
    - **Oduist Connect FreeSWITCH** for FreeSWITCH
    - **Oduist Connect Asterisk** for an existing Asterisk PBX

6. Optionally install the business-record bridges, which attach calls to the
   Odoo records they belong to (see
   [Calls and Business Records](../user/business-records.md)):
    - **Oduist Connect CRM** — leads and opportunities
    - **Oduist Connect Helpdesk** — tickets
    - **Oduist Connect HR** — employees
    - **Oduist Connect Sale** — sale orders
    - **Oduist Connect Account** — customer invoices
    - **Oduist Connect Project** — tasks and projects

    Each bridge depends only on `connect` plus its own Odoo app, so they are
    independent of the telephony provider you chose above and can be combined
    freely.

## Post-Installation

Each integration has a submenu inside **Connect**. For Telnyx, open
**Telnyx → Configuration → Settings** to enter credentials. Shared options
live in **Connect → Configuration → Settings**.

For a Telnyx installation, open **Telnyx → Verify your installation** in
the documentation. Inside Odoo, install **Oduist Connect Book** and open
**Connect → Documentation → Admin Guide** to find the same checklist.

- [Core Configuration](core-setup.md) — General settings, transcription
- [Twilio Setup](../../Twilio/index.md) — Twilio account, SIP domains, WhatsApp
- [FreeSWITCH Setup](../../FreeSWITCH/admin/freeswitch-setup.md) — FreeSWITCH server, gateways, endpoints
- [Asterisk Setup](../../Asterisk/admin/asterisk-setup.md) — Sidecar agent, endpoints, config snippets
