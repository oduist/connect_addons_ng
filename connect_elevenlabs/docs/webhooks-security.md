# Webhooks and authentication

Set the public Connect API URL to HTTPS. On the Delivery tab, register
or verify the signed endpoint. Odoo stores the HMAC signing secret on
the server. On a linked agent, use **Publication → Set agent webhooks**.
This selects initiation and post-call delivery for that agent. Use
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
