# 101. Keep telephone payments outside the call ledger

## Context

Telnyx [Pay over Voice](https://developers.telnyx.com/docs/voice/programmable-voice/pay)
can collect payment details on its own IVR through a payment connector.
Telnyx documents suspension of audio capture during an active Pay session.
That protection does not apply to a caller dictating details to a person,
an ordinary Gather step, earlier audio or a custom application.
[TeXML Pay](https://developers.telnyx.com/docs/voice/programmable-voice/texml-verbs/pay)
can send payment metadata, masked values, processor identifiers and error
details in both progress and action callbacks. An ordinary call status
handler is not an appropriate receiver for that data.

## Decision

Limit Connect to an administrator-initiated read-only check for the existence
of test and live connectors. Discard configuration, names, credentials and
identifiers. The check is not a processor test or proof of compliance.
Do not start a Pay session, charge, tokenize, capture digits, build payment
routes or post accounting entries. No new model or access group is needed.

Decline payment forms before ordinary TeXML handling, even on a trusted
signature. Omit whole payment payloads and rendered Pay instructions from
debug output. Custom TeXML is an administrator-controlled external
integration and must not send Pay callbacks to the standard endpoints.

## Conditions for a separate implementation

Confirm the merchant, processor, business case and responsibilities first.
Use an isolated test connector and dedicated nonrecorded route, independent
of live accounts, employee phones and AI. Require explicit payment intent,
a fixed currency and an amount derived from an authorized document. Design
a minimal signed result contract, idempotent reconciliation and separate
accounting permissions. Verify recording, transcription, events, edge logs
and backups with synthetic fixtures before considering a live route.
