# 071 — Versioned Telnyx call flows

## Problem

The existing form owns IVR, salesperson fallback, announcements and
voicemail. Compiling a visual draft straight into its fields would change
live calls while editing and erase combinations the graph cannot represent.
A caller can also be inside a menu or waiting in a queue when an
administrator publishes another version.

## Decision

Keep the existing call flow as the entry point. Its unmodified renderer
is a terminal **Form settings** node. Opening a form with no graph starts
with Start → Form settings in memory. Saving that draft leaves every form
field and production route intact. Form settings and referenced resources
stay live. Rollback restores routing and layout, never old credentials,
contact data, audio content or independent resource settings.

Store one mutable draft and immutable numbered publications in
`connect.telnyx.flow.version`. Persist graph and layout separately. Lock the
flow and check an edit revision on saves, publication and rollback. Validate
the entire directed graph before activation, including unreachable nodes,
missing exits, unsupported keys and cycles. A rollback publishes a fresh
copy, keeping intervening history. Limit cycles to bounded retries within
the IVR node. Use the existing calendar, group, queue, sound, extension and
mailbox implementations. Keep provider-specific logic in connect_telnyx.

Connect administrators manage drafts and publication. Connect users can
read published versions in their active companies. Show them the node
types, ports and connections without exposing raw destinations, contact
identities, private mailbox membership or hidden resource identifiers.
Restrict the raw graph to administrators. A preview never calls a carrier
or executes custom TeXML or Python.

Pin the published version and current step to the original call. A signed
POST to `/telnyx/webhook/flow/<step>` may advance the stored node only for
that parent call. Validate the server-side cursor and consume it under
lock. Use the original queue dispatch callbacks and branch on that queue's
timeout or overflow only when it was entered from the pinned graph.
Decline stale callbacks, second entries into the same flow and paths that
could re-enter a queue on the same ledger row. A missing referenced
resource at runtime must not select a different destination.

## AI Gather

Use the existing versioned, single-use flow POST for TeXML AIGather.
A node declares up to eight named scalar answers. The server generates
the JSON Schema, validates the decoded result independently and routes
only to wired exits. A value from a caller must never become a resource
ID, phone number, expression or model name. Preview uses the same
validator on sample JSON without invoking Telnyx. Discard history and
answers by default. An administrator may opt into retaining just the
validated fields on the company-scoped call. Public diagrams omit
the greeting, field definitions, retention choice and comparison.

The [AI Gather callback](https://developers.telnyx.com/api-reference/callbacks/texml-ai-gather)
is a signed form. Require unambiguous routing fields. Bind the response to
the parties, account and connection supplied on entry, using a local
fingerprint so a SIP URI is never copied into the cursor. An identity
conflict cannot consume the prompt. A repeated status or result on an
otherwise valid call can safely take the wired incomplete exit. Neither
the encoded history nor the result belongs in diagnostic payloads.
