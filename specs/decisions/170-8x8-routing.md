# ADR-170 — 8x8 session routing and webhook authentication

This records the existing implementation retrospectively. Earlier 8x8
references shared a number with the [Telnyx sound library](066-telnyx-sound-library.md).

## Context

A single 8x8 session can generate separate events for its legs. A click-to-call
request initially knows the session identifier, before the first leg arrives.
Odoo must also return the next action when the provider calls back.

## Decision

Correlate the shared call by session and the channels by leg. Adopt the
pre-created channel on the first event. Return JSON callflows from Voice
Call Action, carrying the routing step in `clientActionId`. Keep the builder
and step dispatch inside the 8x8 provider.

Validate the shared webhook token before dispatching events as the webhook
user. With verification enabled a missing configured token rejects the request.
The header and URL forms accepted by the [validator](../../connect_8x8/controllers/token_auth.py)
make the complete webhook URL sensitive.

Handle the events of one session one at a time with an advisory lock, since
the action and the status of a new leg can arrive together. A webhook can also
arrive before the click-to-call transaction commits. The next event then joins
the leg it logged with the pre-created channel.

Odoo 15 treats every JSON body as JSON-RPC. A `post_load` hook there selects
ordinary HTTP dispatch for JSON posts to `/8x8/webhook/`.

## Consequences

Exercise event replay and both legs in [routing tests](../../connect_8x8/tests/test_routing.py).
Validate real callback order, recording delivery and outbound caller IDs
against an 8x8 test account before claiming live interoperability.
