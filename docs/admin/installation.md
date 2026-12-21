# Installation

## Requirements

- Odoo 17.0, 18.0, or 19.0
- Python packages: `phonenumbers`, `jinja2`, `openai`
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
    pip install phonenumbers jinja2 openai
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

## Post-Installation

Each integration has a submenu inside **Connect**. For Telnyx, open
**Telnyx → Configuration → Settings** to enter credentials. Shared options
live in **Connect → Configuration → Settings**.

- [Core Configuration](core-setup.md) — General settings, transcription
- [Telnyx setup](../Telnyx/admin/telnyx-setup.md) — Account, assistants, call flows and messaging
- [Telnyx installation checks](../Telnyx/admin/verify-installation.md) — Offline checks and live call acceptance
- [Twilio Setup](twilio-setup.md) — Twilio account, SIP domains, WhatsApp
- [FreeSWITCH Setup](freeswitch-setup.md) — FreeSWITCH server, gateways, endpoints
- [Asterisk Setup](asterisk-setup.md) — Sidecar agent, endpoints, config snippets
