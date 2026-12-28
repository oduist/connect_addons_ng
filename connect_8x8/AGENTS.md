# connect_8x8 — agent notes

Module-specific guidance. The repository-wide rules in the root `AGENTS.md`
still apply. See [8x8 routing](../specs/decisions/170-8x8-routing.md)
and [webhook handlers](controllers/eightx8_webhooks.py).

## Mental model

- A call is a **session**: the first leg and the legs bridged to it, one at a
  time. A ring group adds one leg per user it rings. Odoo keys the ledger by
  `eightx8_session_id` on `connect.channel`/`connect.call`; leg ids
  (`callId`) are channel `sid`s. Click-to-call pre-creates the agent leg with
  `sid = sessionId` and the first webhook adopts it.
- Odoo answers the **VCA** webhook with the next callflow; the step it is in
  travels in `clientActionId` (`user:<id>:dial`, `callflow:<id>:gather:<n>`,
  `callflow:<id>:ring:<n>`, `script:<id>`) and is dispatched in
  `connect.call.eightx8_on_call_action`.
- Only five callflow actions exist. Do not add builder methods for actions 8x8
  does not have (record, pause, dial, conference, sendDtmf).

Keep token validation in `controllers/token_auth.py`. Exercise all supported
authentication methods, replayed deliveries and rejected requests in
`tests/test_webhook_access.py` and the routing tests.

## Debugging a call

1. Enable **Debug Mode** in Connect general settings: every webhook payload
   and every rendered callflow is written to `connect.debug` (signed URLs and
   tokens redacted by `models/utils.py`).
2. `connect.call.eightx8_session_status` / `eightx8_last_action` and the
   **Error** tab carry the VSS outcome (`VSS_ERROR_MESSAGES` in
   `models/call.py` explains the codes; `-2008` = caller ID not whitelisted,
   `-1002`/`-2005` = bad speech profile).
3. Settings → *Last Registration* shows which webhooks the last sync
   registered. `GET .../webhooks` on the voice subaccount lists them live.

## Live testing

Caller-ID whitelisting, recording push and the exact VCA cadence after a
bridged leg ends only show on a real subaccount. Test against a real 8x8
account before claiming a routing change works.
