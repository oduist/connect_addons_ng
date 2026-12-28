# Webhooks and authentication

Set the public Connect API URL to HTTPS. On the Delivery tab, register
or verify the signed endpoint. Odoo stores the HMAC signing secret on
the server. On a linked agent, use **Publication → Review agent webhooks**.
Review and publish to select initiation and post-call delivery for that agent. Use
**Replace workspace defaults** only if every agent using workspace
defaults should point to this database.

The initiation endpoint is `/connect_elevenlabs/conversation_initiation`.
Odoo tools and initiation use the `x-elevenlabs-agent-token` header.
Post-call delivery to `/connect_elevenlabs/post_call` uses the timestamp
and HMAC in `ElevenLabs-Signature`. Allow raw request bodies through the
reverse proxy unchanged. Audio delivery is optional.

**Rotate token** creates a new local token. Publish the managed internal
tools and reapply the relevant agent or workspace delivery settings within
24 hours. Update any external tool configurations that used the old token.
Choose **Revoke previous token** after testing. In an incident, revoke the
old token immediately and expect tools to fail until updated. Rotation does
not change the API key or HMAC secret.

## Monitor delivery

The inbox accepts signed, timestamped JSON for linked agents. It rejects
bad signatures, unknown agents and unsupported event types. A successful
response confirms receipt. An Odoo scheduled action processes pending events
every minute, retries failures with backoff and exposes failures in
**Configuration → Delivery log**. Use **Retry** after correcting a
permission or connectivity problem. The inbox clears successful payloads and
expires delivery records after seven days.
The inbox retains routing identifiers, approved history fields, attachment
references and tool execution status. Raw tool requests, tool results,
headers and model traces are discarded before storage. Unresolved outbound
API receipts remain until an administrator checks the provider result and
marks them reconciled.

Use **Settings → Conversation history** to recover a date range for one
agent or all linked agents. Each recovered ID goes through the same inbox.
New phone calls and their recordings use the original start time when
available. Existing call dates are preserved on import and replay.
A conversation that is still in progress is stored without closing its
call. The post-call delivery or a later recovery links the call and its
recording.
The default local retention is 30 days. An earlier provider deletion time
wins. The hourly cleanup clears expired Odoo conversation content, including
the related ElevenLabs transcript and summary. The phone ledger remains.
Reducing the local limit also applies to existing content. A longer limit
applies to new conversations only. Existing ones keep their earlier expiry.
Choose zero days for no local time limit on new conversations.

On the agent's **Privacy** tab, compare the draft
with **Published zero retention**. Either setting blocks new history,
personalized call context and the creation of a native ElevenLabs phone
record at initiation. A separate carrier may still keep its own call ledger.
The published setting also clears existing content at the next cleanup.
Content already exported to
another system has that system's own retention policy.
