# 069 — Personal and shared Telnyx mailboxes

## Problem

The legacy voicemail widget follows access to the whole call. A shared
inbox has different readers, and a queue can ring employees who should
never get its voicemail. A repeated provider callback must not create
multiple messages or notifications.

## Decision

Keep legacy unassigned voicemail on the call. For a configured mailbox,
bind its destination to the parent call before returning TeXML. Only
the signed completion callback for that call may dispatch to the bound
mailbox. Never accept a mailbox ID from the recording payload. Keep
one message per provider recording ID. Use a unique constraint and
enqueue notifications in the same transaction. The Record action
terminates explicitly, so the provider cannot redisplay the calling
menu after a recording.

Mailbox membership belongs to Odoo users and is scoped to the current
company selection. Assign one owner for a personal mailbox or a set of
members for a shared one. Connect users can read their own and assigned
mailboxes, play messages and move messages between fixed folders.
Administrators manage membership and deletion. Folder changes use an
explicit server command with a current access check. They apply to all
readers of the mailbox. Membership never grants access to the underlying
call or to other members' user details.

Do not store provider media links on these calls. Store a recording ID
on the private message, refresh its download URL on demand and proxy the
audio after checking message access. No attachment on an unrestricted
record, no audio or secret link in notification emails. Email notifications
are opt-in.

Optional telephone retrieval uses a signed domain call from an assigned
employee's registered credential, a numeric mailbox extension and a PIN.
Store only a salted hash. Keep DTMF out of the call log, reject duplicate
or expired challenges and bound attempts. Web playback uses the signed-in
Odoo identity and current record rules.
