# 081. Human callback commitments

## Problem

The assistant can record a request on the original call. A receptionist's
call may not belong to the person who needs to call back. Extending call
visibility or creating a contact for every unknown caller would disclose
unrelated information or manufacture contact data.

## Decision

An opt-in extension of register_call_request creates a company-owned
connect.telnyx.callback and schedules a standard Odoo phone activity
there. The existing agenda owns rescheduling, calling and completion.
The activity deadline is the operational date. An agreed exact time is
retained separately in UTC along with its original offset. This operation
never dials or schedules an automated AI call.

The linked call selects the phone, company and fallback recipient.
Only a configured employee in that company may receive the request.
The AI supplies a title, short context, confirmed callback intent and
optional absolute time. Never use a model-supplied phone or employee ID.
Serialize by call, enforce one request per source call and acknowledge
retries without reopening completed work or duplicating the chatter note.

Connect users can read and process only their assigned requests in
selected companies. They cannot create, delete, reassign or change the
origin, number or requested time. Administrators manage all requests
within selected companies. Only administrators see the source link.
The assignee's access to the underlying call is unchanged.

The HTTP tool takes the local write lock in [ADR-146](146-connect-telnyx-ai-assistants.md) before assigning
the activity. A simultaneous delivery can then observe the committed
request and return its actual state instead of failing uniqueness.
