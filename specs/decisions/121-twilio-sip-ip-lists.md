# 121. Treat SIP IP lists as shared resources

## Context

A [SIP IP access list](https://www.twilio.com/docs/voice/sip/api/sip-ipaccesscontrollist-resource)
can filter requests for several domains or trunks. Editing one address
changes access for every consumer. Deleting a list in the course of
retiring a domain would create an unsafe ownership assumption. A timeout
after creating a list cannot reliably be resolved by its friendly name.

## Decision

Give Connect administrators full ACLs on `connect.twilio.sip.access.list`
and `connect.twilio.sip.address`. Connect users and the webhook have no
direct access. Keep the child rows as a verified snapshot for the parent
form. Changes use the parent review workflow. A local unlink never issues
a Twilio DELETE. Store the account, region and stable parent and member SIDs.
Import by explicit identifier. Never claim ownership of an imported list.

Use the existing controls for SIP routing and list changes. Review one name,
one IPv4 entry or one list removal at a time. Compare the last read with a
fresh remote snapshot. Re-read all visible domain and trunk associations,
the affected entry and list membership before application. Bind the same
short-lived administrator review to that data. Reject an ambiguous CIDR,
overlap or removal of the final address on an attached list. Removing
an empty list requires Connect creation, zero consumers and explicit
confirmation. Mapping changes remain on the domain (ADR-110).

A post-write read verifies the requested effect. An unknown create result
stays locked until the administrator identifies the actual SID or verifies
that Twilio made no change. Never guess by display name or automatically
retry a write after losing its response.
