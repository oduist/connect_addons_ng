# 110. Separate account discovery, local import and route publication

## Context

The account sync mixed reads, publication of TwiML, SIP provisioning, URL and
region changes, credential migration and local removals. A list can be partial.
A number can also belong to a trunk, a different application or another team.
An Odoo transaction cannot roll back a Twilio update.

## Decision

* Keep the quick access check read-only. Add a scoped catalog review on the
  existing administrator settings record. Load every page using bounded,
  account-scoped SDK reads. Rebuild requests from validated page cursors.
  Never send credentials to an approval or pagination URL supplied by data.
* Compare the complete result with local numbers, caller IDs, WhatsApp
  senders and templates. Preserve ignored records, routes, defaults, template
  drafts, absent records and ambiguous matches. Do not claim a new SID for a
  previously bound number. SIP domains, applications and service pools have
  independent lifecycles. No account-wide sync provisions or removes them.
* Show the proposed changes, then read the remote and local state again on
  explicit import. Require the same administrator, account, scope and
  short-lived revision. Any failed page or stale review stops that operation.
  All local writes share an Odoo transaction and suppress remote hooks.
* Publish one selected route at a time after a fresh comparison. Separate
  voice, SMS, sender callbacks, WhatsApp voice applications and regional
  routing. Protect trunk and application assignments. Never transfer an
  ignored number. Use verified callbacks and an explicit administrator
  switch, off by default. Keep the report free of remote URL credentials,
  queries, paths and message bodies. The old bulk sync commands lead to
  review only. Preserve existing managed TwiML publication (ADR-107).
* Require a verified form for the configured account on signed callback
  paths, including legacy actions. Use the original multivalue form for
  signature verification. Keep legacy verification-off installations
  compatible where supported. They cannot use protected voice operations.

## Consequences

The database keeps no copy of an account export. The preview and revision
live on the admin-only settings singleton. The UI supplies the exact displayed
revision. Confirmation locks the singleton before network access, so two
browser tabs cannot silently confirm each other's review. A later review replaces an
earlier one. A digest detects drift but Twilio has no cross-resource lock.
After a timeout, compare again before retrying. A change to the remote URL
cannot be rolled back by reverting the addon. Administrators retain the old
configuration separately for recovery. Missing resources remain available
for deliberate reconciliation. This costs a second read and avoids assuming
that absence means deletion or that a local edit grants ownership.

## Webhook signing during migration

Support Twilio's [shared key headers](https://www.twilio.com/docs/usage/webhooks/webhooks-security)
using the provider request validator, independently of the REST credential.
Retain account-token validation by default. Allow an administrator to enable
a transition mode or shared keys only, with one optional overlapping key
for rotation. Pin the algorithm. A supplied but unknown key, malformed
header or algorithm mismatch is a rejection, with no token fallback. The
module never provisions keys or configuration rules in Twilio. The
[configuration API](https://www.twilio.com/docs/usage/webhooks/webhook-configuration)
is outside the scope of regulated PCI and HIPAA workflows.

## Ownership and cleanup

An imported object may still serve another application. Removing numbers,
caller IDs, templates or domains in Odoo is local. Retiring a verified
caller ID requires a specific action and an unused identity. Retiring a SIP
domain requires Connect provenance, disabled deletion protection, no users,
the expected mappings and an empty credential list. Keep the empty list by
default. Permit its explicit cleanup only for an isolated account with no
other domain or trunk and the original list name. Never infer ownership of
a credential from its username. Linking employees associates existing SIDs,
without rotating passwords or deleting them when employees are removed.
Externally managed credentials and pre-upgrade domains stay linked only.
Managed SIP provisioning requires administrator opt-in.

Content drafts have their own create, submit, refresh and remove actions.
Editing a draft keeps its old, immutable remote version. Old approval links
are retained for compatibility and never used as request destinations.

## Voice dialing geographic permissions

[Twilio Voice permissions](https://www.twilio.com/docs/voice/api/dialing-permissions-resources)
are account-wide controls with three independent risk classes. Keep them
separate from Messaging country permissions and from routing publication.
Use the same administrator-only settings singleton and bound review. Listing
destinations is read-only. A write requires named countries, a reviewed
snapshot, current inheritance state and explicit permission to change the
account. Never interpret a search filter as a change set. Require an
additional acknowledgement for opening high-risk ranges or changing account
inheritance. A subaccount cannot change its country flags during inheritance.
Review switching to independent settings as a separate account change.

A successful HTTP acceptance does not prove propagation. Verify every
requested flag or the new inheritance state by reading it back. Report an
uncertain result without resubmitting when checking is inconclusive. Keep
the original Connect dialing behavior. Twilio enforces its current policy,
including high-risk ranges that cannot be reconstructed from a country code.

## SIP authentication on a linked domain

Keep the employee list bound to both
[REGISTER](https://www.twilio.com/docs/voice/sip/api/sip-domain-registration-credentiallistmapping-resource)
and [INVITE](https://www.twilio.com/docs/voice/sip/api/sip-credentiallistmapping-resource).
Editing a secondary mapping must never unlink that list, change employee
credentials or rewrite call routes. Review a single INVITE credential or
[IP access list](https://www.twilio.com/docs/voice/sip/api/sip-ipaccesscontrollistmapping-resource)
mapping or a display-name change on the primary list. Only administrators
can inspect or change the configuration. Bind confirmation to the account,
region, domain, mapping collections and membership of the selected list.
Guard against username collisions. Show counts and IP ranges to the
administrator, without persisting SIP usernames or passwords in a review.
An additional credential list delegates calling rights to its members.
An IP list can restrict an existing PBX. Require an explicit acknowledgement.

Use the documented Auth/Calls and Auth/Registrations endpoints by default.
The SDK also exposes direct domain mappings in the pinned API specification.
Their behavior relative to the newer paths is not a portable contract.
Keep this compatibility mode explicitly selected per operation. Require a
matching domain identifier in the direct response. Do not retry one path
through the other or write both. Reconcile an uncertain response with reads
and keep the domain protected from retirement when additional mappings exist.
