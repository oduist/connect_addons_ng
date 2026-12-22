# 113. WhatsApp sender onboarding, verification and typing

## Context

The Channels API can register an additional WhatsApp phone for an existing
WhatsApp Business Account. It omits the Twilio account from sender responses.
Profile changes can succeed while the new display name still needs review.
A phone verification code is a temporary credential. Typing in WhatsApp
also sends a read receipt to the customer.

## Decision

Use the existing WhatsApp sender and settings. Keep the first sender and
the WABA's initial onboarding with Twilio. For registration, check the
active account with its Auth Token, find the existing WABA and reject a
number already registered there. Bind a confirmed XE to the local record.
The import path can recover a registration with an uncertain result.
A reviewed update may change profile data only. Keep the submitted name
and the current name distinct. Keep application and webhook publication
in the routing review. A remote removal needs its own opt-in, an exact
owned XE, a fresh dependency check and typed confirmation. Preserve the
local record and message history.

Prompt for the verification code in a dedicated browser control. Pass the
code once over the authenticated session to the selected sender. No Odoo
field, URL, review, activity, error or history stores the code. Require
the same active account and pending remote verification at submission.

Typing is an explicit action, disabled by default. Require a recent
authenticated inbound message, a matching sender, a supported channel,
a user who can reply and the linked document's access checks. Show the
read-receipt effect to the operator. Opening a form, typing locally and
retrying a message never trigger the indicator. Estimates are independent,
admin-only reads. Never set or infer a bid from them.
