# Maintenance

After an upgrade, verify the workspace with **Test connection**, refresh
catalogs and check agent links. Load the remote configuration on older
linked records before making changes. Verify Twilio numbers and extensions
only where the Twilio bridge is installed.

If a previous upgrade stopped after the main module changed version but
before the Twilio bridge was installed, update the Apps list. On a backup
copy, install `connect_elevenlabs_twilio` explicitly while upgrading Connect,
Twilio, ElevenLabs and the installed extensions. Check the original agent,
number, extension, transfer tool and document links before resuming calls.

A permission error can concern the API key or plan. Use individual imports
to isolate the missing access. A missing resource is never recreated
automatically. If a write times out, check the destination before trying
again. Refresh the agent before reviewing further changes.

Keep API keys, signed links, recordings and webhook payloads out of logs
and support tickets. Use a new key for each environment and disable
production callbacks in test copies.
