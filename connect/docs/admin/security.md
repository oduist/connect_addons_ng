# Security

## Security Groups

Connect defines four security groups.

| Group | XML ID | Purpose |
|-------|--------|---------|
| **Connect User** | `connect.group_user` | Read access to calls, messages, recordings. Can make calls and send messages. |
| **Connect Supervisor** | `connect.group_reporting` | Connect User access and aggregate reports for selected companies. |
| **Connect Admin** | `connect.group_admin` | Full CRUD on all Connect models. Can configure settings, users, callflows. |
| **Connect Webhook** | `connect.group_webhook` | Create and read access for webhook-created records. Used by the system webhook user. |

### Assigning Groups

When you create a PBX user and link it to an Odoo user, the Connect User group is automatically assigned. An Odoo administrator receives Connect Admin instead. Assign **Supervisor** or **Admin** in Odoo user settings. Supervisors
can select **Company totals** on the dashboards. They have no additional
record, recording, cost, mailbox, queue or document access. The role also
excludes individual contact and recording filters in company totals.
Use the Odoo company switcher to choose the companies to report on.

### Users without a Connect group

An internal Odoo user who belongs to none of the Connect groups sees no trace
of Connect:

- **The Connect app is hidden.** `menu_connect_root` is gated on Connect User /
  Connect Admin, so the app and every provider submenu under it are absent from
  the apps menu.
- **The Calls / Messages smart buttons are hidden** on partners, leads,
  employees, sale orders, invoices, tasks, projects and helpdesk tickets. Their
  counts are computed with `sudo()`, so before the gate the buttons rendered for
  everyone and only failed on click.
- **The web phone does not load.** The provider bootstrap RPCs answer "not
  enabled" for such a user, so no softphone widget registers and the browser
  does no PBX lookups on page load.

Two things this deliberately does **not** do:

- **A direct URL still returns an `AccessError`.** Hiding the menu is not a
  permission; the access rules are what answer for a user who navigates to a
  Connect page by URL, bookmark or a restored last action. Grant Connect User
  to a user who is meant to have access.
- **It does not restrict their own user record.** Reading `res.users` —
  their own preferences, or any read whose field list covers the PBX-user link —
  works normally for every internal user. The PBX user records themselves stay
  unreadable to them.

## Access Control Matrix

| Model | User | Admin | Webhook |
|-------|------|-------|---------|
| Calls | Read, Write, Create | Full | Read, Write, Create |
| Channels | Read | Full | Read, Write, Create |
| Messages | Read, Write, Create | Full | Read, Write, Create |
| Recordings | Read | Full | Read, Write, Create |
| PBX Users | Read | Full | Read |
| Numbers (per provider) | Read | Full | — |
| Caller IDs (per provider) | Read | Full | — |
| Extensions (per provider) | Read | Full | — |
| Call Flows (per provider) | Read | Full | — |
| Endpoints (per provider) | Read, Write (own) | Full | — |
| Settings | — | Read, Write, Create | — |
| Favorites | Full | Full | — |
| Debug Log | — | Full | Read, Create |

Numbers, caller IDs, extensions, call flows and endpoints are per-provider
models owned by `connect_twilio`, `connect_freeswitch` and `connect_asterisk`;
their access rules ship with those modules and follow the same pattern.

## Protected Fields

The settings forms show these saved secrets as asterisks to everyone:

- **OpenAI API Key**
- **Twilio Auth Token**
- **Twilio API Secret**

The stored values can be read only by Odoo users with the access-management
right (`base.group_erp_manager`).

## Webhook Security

### Twilio

When **Verify Requests** is enabled in settings, all incoming Twilio webhooks are validated using the `X-Twilio-Signature` header. This ensures requests genuinely come from Twilio.

!!! warning
    Always enable request verification in production. Disable only for development/debugging.

### FreeSWITCH

FreeSWITCH requests (`/freeswitch/xml`, `/freeswitch/webhook/*`) must carry the shared webhook token. Odoo rejects a request without the valid token, and every request while no token is configured. The token travels with each request, so use HTTPS or a trusted network and restrict access with firewall rules.

### Webhook User

A special inactive Odoo user (`connect.user_connect_webhook`) is defined in core data. All webhook handlers use this user's context to process provider events with explicit model permissions. This user belongs to the Connect Webhook group and has read-only access to PBX users so routing callbacks can resolve their destination.

## Record Rules

- **Users** see only calls, messages, and recordings associated with their PBX user account. Messages without a sender, such as incoming ones, are visible to every Connect user
- **Users** cannot change the text, numbers, status or sender of a sent or received message. The message form shows them read-only to everyone, Admins included. Everyone, including Admins, can link a message only to a record they can open
- **Admins** see all records across all users
- PBX user records are restricted: each user can only see their own PBX user record

## Best Practices

1. **Use HTTPS** — Both Twilio and Verto WebRTC require secure connections
2. **Enable request verification** for Twilio webhooks in production
3. **Restrict FreeSWITCH access** — Use firewall rules to limit which IPs can reach `/freeswitch/*` endpoints
4. **Rotate API keys** regularly
5. **Limit admin access** — Only grant Connect Admin to users who need to configure the system
6. **Deploy the SIP firewall** — for any FreeSWITCH host exposed to the
   public Internet, run the [SIP Firewall service](../../FreeSWITCH/admin/firewall.md). It
   blocks brute-force registrations at the kernel level and gives you
   an audit trail of every authentication attempt inside Odoo.

### Company access to the call ledger

Calls, channels and recordings follow the companies currently selected
in Odoo, including when opening a record directly. Existing per-user rules
also apply. A routing company takes priority, followed by the contact's
company and then the original employee. A private contact must belong to a
selected company. Shared and unmatched calls without an identified company
remain subject to normal ownership rules. Recording, transcription and
billing amounts are hidden from ordinary employees.

The click-to-call source is recorded only for a readable document.
The raw origin model and ID are restricted to Connect administrators
and webhook processing. The **Called From** reference checks source
document access for the current viewer.

## Document counts in phone cards

A contact card only shows business actions supplied by installed bridges.
Allow access to the relevant application as well as Connect. Counts use
the current employee's read permissions and record rules. Selecting a
company narrows the search to that company and shared records. Creating
a document requires separate creation access and normal form validation.

## Audio playback

The standard Odoo recording and voicemail proxy checks the reader's access
on each request, including requests for a portion of the audio. Preserve
the private, no-store response headers through any reverse proxy. Provider
download failures log the response status or error type without signed links.
Explicit downloads can remain on the listener's device.

## Automatic lead and ticket ownership

An explicit routing company on a call limits automatic CRM and Helpdesk
links to records in that company. The customer may be a shared contact.
An employee outside the company cannot become the fallback assignee.
Review the default Helpdesk team if tickets are missing for routed calls
in an installation with multiple support teams.
