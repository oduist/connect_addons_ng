# FreeSWITCH

Read the [spec](../specs/connect_freeswitch.md) and [deployment guide](deploy/AGENTS.md)
before changing image inputs, configuration or service contracts.

- Odoo renders the directory, dialplan and Sofia profile from
  `data/fs_templates.xml` through `controllers/freeswitch_xml.py`. Check the
  rendered XML, including an installation without gateways. Preserve the
  [external profile](../specs/decisions/047-freeswitch-sofia-external-profile-unconditional.md).
- Preserve the shared-token checks in `controllers/token_auth.py` and the
  separate firewall credentials. Check both missing and invalid credentials.
- Exercise CDR replay, sibling legs and recording arrival order for ledger
  changes. For Verto changes run `node --test tests/verto_client.test.mjs`
  from this directory and verify registration and call controls in a browser.
- For dialplan changes check affected consumers such as Pipecat and Dograh.
  Validate schedule changes with the optional Website bridge.
