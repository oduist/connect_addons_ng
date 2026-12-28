# Agents, tools and voices

## Edit an agent

Save an agent locally and open **Publication**. Select **Review changes**.
The comparison lists pending fields and concurrent remote changes. Resolve
a conflict by copying the desired edits, loading the current version and
reapplying those edits. Review again. **Publish** sends the reviewed
changes. A stale review requires a new comparison. On first publication,
ElevenLabs creates a main branch and an initial version. Odoo loads their
IDs on **Publication**. Use **Versions** to work on a separate branch.

**Load remote** replaces the local draft with the fields supported by the
form. The Advanced tab shows the last remote configuration with sensitive
fields masked. Enter a partial JSON object there for settings without a
dedicated field. Keys can include `conversation_config`, `platform_settings`,
`workflow`, `tags` and, on existing agents, `procedures`. Use a workspace
secret reference for credentials. Keep a single source for each setting.
Give each procedure its `procedure_id` and a published `version_id`. The
agent's other procedures stay attached.

Each prompt edit adds a **Prompt Version**, including edits made after
selecting an earlier version. Loading a remote agent also loads the
transfer rules whose target agents are linked in Odoo. Publish every
transfer target and enter its condition before publishing the rules.

Choose an active language model and an optional fallback from **Models and
dictionaries**. An existing deprecated model remains visible until you
choose its replacement. The language is a code such as `en`, `ru` or
`pt-br`. Choose the conversational voice and audio formats separately from
the voice used to generate call-flow prompts. Use **SIP → Register or
update SIP** to create the agent identifier and restrict inbound sources.
Check the allowlist before enabling traffic.

New voice agents start with **Eleven v4 Turbo**. Existing agents keep
their saved speech model. For **Flash** and **Turbo**, choose **v2** when
the primary language is English and **v2.5** for other supported languages.
This agent restriction applies even if English appears in the general
v2.5 speech catalog. When changing the primary language, review **LLM /
TTS → Speech model** before publishing. ElevenLabs switches versions for
[additional languages](https://elevenlabs.io/docs/eleven-agents/customization/voice/customization/language).

In an interface language that is not an **Additional Language** of the
agent, **First Message** edits the main greeting. In an additional language
it edits that translation.

Import maps translated greetings to installed Odoo languages when a locale
is available. A preset without a matching locale stays in ElevenLabs.
Editing a greeting preserves its voice overrides and the other languages.
Removing an **Additional Language** removes that entire preset on publication,
including its voice overrides. Review the removal first. If another editor
changed the preset in ElevenLabs, reload it before removing it. Unrelated
dynamic variable values remain in place when you change the prompt.
Check the full prompt and any removed system tools in the review. The
Advanced tab accepts additional fields. Edit a value already shown in the
agent form through its own control. The publication check uses the token
limits and synthesis languages available in the imported catalog.

Importing a dictionary catalog leaves agent versions in place. To upgrade
them, refresh the catalog and choose **Use latest dictionary versions** on
the agent. Review and publish the version changes. If someone changed the
same dictionary version remotely, reload and repeat the review.

## Tools

Save tools as local drafts. Publish each webhook or client tool before
assigning it. Use a relative path for Odoo tools. Remove credentials,
fragments and sensitive query parameters from URLs. External HTTPS tools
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
the call. The context expires when the caller's phone leg ends or after 24
hours. On a native ElevenLabs number it also expires at post-call
processing. A previously linked Odoo webhook can be updated if its name and
URL still match. Other external tools remain read-only.

Open **Recent executions** to check the latest 25 invocations, their
latency and failures without recording request bodies.

## Booking meetings

The calendar tools use the verified call's company and an active internal
organizer. Use an IANA time zone such as `Europe/Paris` or a whole-hour UTC
offset. If omitted, the organizer's time zone applies. Availability covers
08:00 to 18:00 local time. At a daylight saving transition, choose a unique
time or supply a fixed offset. The booking tool rejects overlaps. All-day
events and accepted or unanswered invitations block time. Events shown as
**Available** and declined invitations do not. The agent reads existing
appointments in the organizer's time zone.

The agent can list or cancel an appointment booked through Connect for this
customer while the customer is still an attendee. Manage older unmarked
invitations, group meetings and recurring events in **Calendar**.

## Returning users

In **Privacy**, keep the remote policy by default. To enable provider-side memory, select the amount of context and at least one trusted identity source. The backend identity uses a pseudonymous Odoo user and company identifier in authenticated text chats. A caller number alone does not establish a backend identity. Reassigned accounts can disclose information to the wrong person. Choose provider-asserted identities only after reviewing that risk. Review and publish the policy. User memory is unavailable in zero retention mode.

Read and apply the workspace-wide memory lifetime separately under **Settings → User memory**. Use **Configuration → API catalog** for authorized identity lookup, export, erasure, opt-out or individual fact removal. Confirm the customer before processing a request. Erasure requires a managed agent. The catalog does not cache customer memory. Deleting a conversation in Odoo does not erase the provider’s customer memory.
