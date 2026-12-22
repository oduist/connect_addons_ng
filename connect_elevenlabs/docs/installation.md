# Install ElevenLabs

Install the Python dependencies from the repository requirements file into
the Python environment used by Odoo. Restart Odoo and update the Apps list.
Install **Oduist Connect ElevenLabs**. Odoo installs Connect and Calendar.

Set the public HTTPS address in Connect settings before connecting tools or
webhooks. Use an ElevenLabs key for this database with access to the resources
you want to manage. Keep the key on the server.

## Optional Twilio integration

Install and configure **Oduist Connect Twilio** to route its numbers and
extensions to an agent. Odoo installs **Oduist Connect ElevenLabs for Twilio**
automatically when both providers are present. The bridge adds Twilio call
routing, extension transfers, published directory entries, WhatsApp calling
and generated prompts for call flows and voicemail.

When upgrading a site with Twilio, deploy both add-ons and update the Apps
list before upgrading ElevenLabs. Verify that the bridge is installed. Check
the number destination, published extensions and the agent's SIP identifier.
The existing Knowledge migration stays in the main module.

For sales tools install ElevenLabs Sale. For ticket tools install ElevenLabs
Helpdesk with Odoo Enterprise Helpdesk.

## Upgrade an existing database

1. Back up the database and filestore. Install the pinned dependencies on
   each Odoo worker, deploy the main module and bridge together, restart
   Odoo and update the Apps list.
2. Upgrade ElevenLabs and all installed ElevenLabs extensions. You can
   include Connect and Twilio in the same upgrade. On older databases
   include the former Knowledge extension if installed. Check the
   bridge if Twilio is present. Verify the existing knowledge links, agent
   IDs, number destinations and published extensions.
3. Use **Settings → Test connection**. Keep the existing callback URL and
   token unless you intend to change them. Check each affected tool's URL
   and choose **Tools → Publish tool**. The customer tools now require both
   the active call reference and the matching channel identifier.
4. Open **Publication → Review agent webhooks** on the affected agents.
   Review the changes, complete required tests and publish. Verify the
   delivery log before enabling calls. Leave workspace defaults in place
   unless you intend to change all agents that inherit them.
