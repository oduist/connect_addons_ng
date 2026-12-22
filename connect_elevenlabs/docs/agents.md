# Agents, tools and voices

## Edit an agent

Save an agent locally and open **Publication**. Select **Review changes**.
The comparison lists pending fields and concurrent remote changes. Resolve
a conflict by copying the desired edits, loading the current version and
reapplying those edits. Review again. **Publish** sends the reviewed
changes. A stale review requires a new comparison.

**Load remote** replaces the local draft with the fields supported by the
form. The Advanced tab shows the last remote configuration with sensitive
fields masked. Enter a partial JSON object there for settings without a
dedicated field. Keys can include `conversation_config`, `platform_settings`,
`workflow`, `tags` and, on existing agents, `procedures`. Use a workspace
secret reference for credentials. Keep a single source for each setting.

Choose an active language model and an optional fallback from **Models and
dictionaries**. An existing deprecated model remains visible until you
choose its replacement. The language is a code such as `en`, `ru` or
`pt-br`. Choose the conversational voice and audio formats separately from
the voice used to generate call-flow prompts. Use **SIP → Register or
update SIP** to create the agent identifier and restrict inbound sources.
Check the allowlist before enabling traffic.

## Tools

Save tools as local drafts. Publish each webhook or client tool before
assigning it. Use a relative path for Odoo tools. External HTTPS tools
receive no Odoo authentication header. Use a dynamic variable for the
call identifier. System tools belong to the agent configuration.

An imported external tool is a reference. Manage its configuration in
ElevenLabs. Use **Check dependencies** before removing a tool. Detaching a
link or deleting an Odoo record leaves the provider resource in place.
Remote deletion is restricted to resources created by this database.

## Updating customer tools

After upgrading the provider and its Sales and Helpdesk extensions, publish
the tools again. Customer actions require the call reference and channel
identifier from the current phone leg. A supplied customer ID must match
the call. The context expires when the conversation closes or after 24
hours. A previously linked Odoo webhook can be updated if its name and
URL still match. Other external tools remain read-only.

Open **Recent executions** to check the latest 25 invocations, their
latency and failures without recording request bodies.
