# 122. Separate BYOC resource publication and outbound carrier choice

## Context

A [BYOC trunk](https://www.twilio.com/docs/voice/bring-your-own-carrier-byoc)
can serve several applications. Outbound calls use a connection policy and
weighted SIP targets. Inbound termination uses a dedicated SIP domain and
may depend on an Interconnect IP record and source mapping. The latter
mapping has no account identifier in its API response. Creating a trunk,
publishing callbacks and switching an outbound carrier have different
operational consequences.

## Decision

Use an administrator-only `connect.twilio.byoc.route` registry with typed
entries for a policy, trunk, termination domain, Interconnect IP record
or source mapping. Store policy members on `connect.twilio.byoc.target`.
Only Connect administrators have model ACLs. Protect remote identities
and membership from direct edits. Verify a source mapping through its
two parents in the selected US1 account. Never promote an employee domain
to a carrier termination domain. Require explicit Interconnect confirmation
for its IP records and mappings. Keep third-party callback routing on
import. Offer callback publication only for a local application and
reviewed Twilio-signed POST endpoints.

Apply one reviewed operation at a time using a fresh remote comparison.
Re-read exact identities, dependencies and applicable target sets. Refuse
a disabled final active target, a destructive change to an imported
resource, or retirement with unresolved dependencies. An unconfirmed write
requires reconciliation. A definite 4xx refusal (except 404, 408 and 409)
changed nothing and leaves an active trunk in service. Do not equate name matching with resource identity.

Selecting the account's outbound trunk requires its own review of an existing
trunk and viable policy. Disablement is explicit. Never silently reroute
an active trunk through the default provider on a local error. Apply BYOC
only to the external telephone customer leg in `Dial/Number` and opt-in
conference invitation paths. The initial click-to-call API call dials the
employee's SIP or Client identity. Agent, WhatsApp and internal extension
legs stay independent. The operator can see a carrier request on the call,
without direct access to route details, endpoints or trunk identifiers.

## From identity and recovery

A SIP From domain controls the identity shown to the outbound carrier.
Verify its existing termination domain and show its inbound trunk in
the review. Choosing it never moves incoming traffic to the new trunk.
Connect can remove an outbound selection even if the carrier resource
is unreachable. This requires the same administrator review, is bound
to the current selection, and leaves disputed remote changes unresolved.
