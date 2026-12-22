# 087. Distinguish conversational handoff from call transfer and background work

The TeXML call, call control ID and original assistant remain the Odoo
routing authority. Telnyx may pass the current conversation and its context
to an approved specialist without dialing a second employee. Never treat
such a transition as permission to operate on an unrelated Odoo call.

Store only the service name, provider assistant ID and reviewed version
of an external Telnyx specialist. An administrator reviews the target in
the portal and explicitly verifies it in Odoo. For this integration,
specialists are terminal, informational assistants with hangup or public
retrieval only. Reject targets with another handoff, external tools or
alternative traffic rules. Do not retain prompts, webhook headers or API
keys from their remote definitions. A fresh check against the reviewed
version before publication detects drift. Native handoffs target the
assistant ID, so portal changes after publication remain a provider-side
operational responsibility.

Reject deployments that would forward the conversation through enabled
observability, an external fallback model, telephony history streaming or
an automatic fallback destination. List the incompatible settings together
using local labels. Never echo the values of webhook URLs, model keys,
external destinations or tool definitions to the administrator.

The managed company assistant owns one handoff tool with one or more
named specialists. Choose a shared or separate voice. Human warm transfers
are independent. Optional delegation is a separate Telnyx setting for a
background model using the current assistant's tools. Preserve the existing
provider default unless an administrator explicitly enables or disables
delegation. There is no client WebSocket or new public Odoo route.

Odoo's TeXML call flow still selects a destination. Once an AI assistant
answers, its optional Telnyx conversation workflow handles dialogue only.
Connect authors a rooted tree with prompt, scripted and terminal specialist
steps. Use stable local keys, one parent and a condition for each branch.
Do not accept arbitrary inline tool definitions on workflow nodes.
Appending instructions keeps the global receptionist and tool policies.
Represent the three update semantics separately. Omission preserves a
portal-managed flow. A validated graph replaces it atomically. Only an
explicit clear selection sends null. For a managed tree, specialist edges
replace the general handoff tool to preserve branch restrictions.

## Reconcile a completed handoff

Telnyx can return two assistant IDs in conversation order and one version
for the final speaker. Keep the existing company call and its receptionist.
Accept this shape only for a conversation already linked to a verified call
channel, with one currently selected, reviewed terminal specialist. Before
importing speech, check the ordered turns against the two participants and
the reviewed target version. A protected call still skips content retrieval.
An array never authorizes tools, structured intake or a new call binding.

Conversation metadata and messages arrive in separate requests. If the
turns already show another speaker while metadata names only the original
assistant, defer the import. Once validated, bind the original and final
assistant IDs and reviewed version to this call with a private fingerprint.
Even another selected specialist cannot replace that conversation on
a later poll.

Telnyx reports the final speaker's ID and version with measurements for
the entire conversation. Flag a verified handoff on the call, identify it
in the quality report and exclude it from receptionist version comparisons.
Keep the specialist configuration restricted to administrators.
