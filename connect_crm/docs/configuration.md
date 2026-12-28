# Configuration & Lead Routing

This page covers how `connect_crm` turns calls into leads: the auto-create
settings, UTM phone attribution, how existing leads are matched to live calls,
and how AI call summaries reach the lead chatter.

## Auto-create settings

Open **Connect ▸ Configuration ▸ Settings** (Connect Administrator only) and
switch to the **CRM** tab. These options are stored on the shared
`connect.settings` singleton.

When two phones hang up together, Odoo can retry a conflicting call update
before posting to the lead. Check the completed call and its linked lead
before manually creating a follow-up.

### Incoming calls

| Field | Default | Description |
|-------|---------|-------------|
| **Auto Create Leads** (`auto_create_leads_for_in_calls`) | Off | Master toggle for incoming calls. When off, no lead is auto-created for inbound calls. |
| **For Answered Calls** (`auto_create_leads_for_in_answered_calls`) | On | Create a lead when an incoming call completed (was answered). |
| **For Not Answered Calls** (`auto_create_leads_for_in_missed_calls`) | On | Create a lead when an incoming call did not complete (missed). |
| **For Unknown Callers** (`auto_create_leads_for_in_unknown_callers`) | Off | Create a lead even for numbers not found in Contacts. |

### Outgoing calls

| Field | Default | Description |
|-------|---------|-------------|
| **Auto Create Leads** (`auto_create_leads_for_out_calls`) | Off | Master toggle for outgoing calls. |
| **For Answered Calls** (`auto_create_leads_for_out_answered_calls`) | On | Create a lead when an outgoing call completed. |
| **For Not Answered Calls** (`auto_create_leads_for_out_missed_calls`) | On | Create a lead when an outgoing call did not connect. |

!!! note "Calls to internal users are skipped"
    Outgoing calls that reach a local PBX user (`called_pbx_users`) never
    auto-create a lead — only external destinations do. Calls to extensions
    and service codes of up to four digits are skipped too, unless the number
    belongs to a contact.

### Options

Shown only when at least one auto-create master toggle is on.

| Field | Description |
|-------|-------------|
| **Default Salesperson** (`auto_create_leads_sales_person`) | Fallback salesperson (`res.users`, non-shared) assigned to the lead when the call has no resolved PBX user. |
| **Leads type** (`auto_create_leads_type`) | Create a `lead` or an `opportunity`. Required; defaults to **Lead**. |

## How auto-create works

Auto-create runs once, in `register_call()`, **when the call has fully ended** —
never during ringing. The direction and final status of the call then select a
rule:

=== "Incoming"

    1. The master **Auto Create Leads** toggle must be on.
    2. `completed` calls need **For Answered Calls**; non-completed calls need
       **For Not Answered Calls**; otherwise **For Unknown Callers** is the last
       fallback.
    3. The salesperson is the user who answered the call, then the user of the
       first called PBX user, then the **Default Salesperson**.
    4. The lead name is the matched partner's name, or the caller number; the
       caller number is stored as the lead `phone` when there is no partner.
       A number that differs from the contact's main phone is stored as `mobile`.

=== "Outgoing"

    1. The master **Auto Create Leads** toggle must be on.
    2. Calls that reached a local PBX user are skipped.
    3. `completed` calls need **For Answered Calls**; non-completed calls need
       **For Not Answered Calls**.
    4. The salesperson is the calling user, then the **Default Salesperson**.
    5. The lead name is the partner name or the called number; the called number
       is stored as `phone` when there is no partner. A number that differs
       from the contact's main phone is stored as `mobile`.

If a call already has a lead linked, or somebody unlinked its lead,
auto-create does nothing.

If a caller has only a display name or withholds the number, Connect skips
phone matching. The usual auto-create rules can still create a lead with that
name. Its **Phone** field stays empty until you supply a number.

## UTM source attribution

Attach a phone number to a marketing source so inbound calls to that number are
credited to it.

- Edit a **UTM Source** (standard Odoo UTM app) and set its **Phone** field. The
  number is unique across sources — reusing one raises *"This phone number is
  already used!"*.
- On an incoming call, Connect looks up the source whose **Phone** is the
  *called* number and sets the call's `source`. Spaces, punctuation and the
  local or international form do not matter.
- Duplicating a source leaves **Phone** empty on the copy.
- When a lead is auto-created (or created from the call form) the matched source
  is copied to the lead's **Source**, so campaign reporting attributes the
  opportunity correctly.

## Matching existing leads to live calls

While a call is still active (`process_call_event()`), `connect_crm` tries to
attach an existing **open** lead to the call record:

- A call started from a lead links to that lead.
- Incoming calls match on the **caller** number; outgoing calls match on the
  **called** number.
- `get_lead_by_number()` searches active leads in non-won stages (or with no
  stage) by normalized `phone`/`mobile`, trying the E.164 form in the company's
  country, the number as received, a `+`-prefixed variant, and the stripped
  number.
- Local numbers on a lead are read in the lead's country, then the country of
  its contact or company.
- Very short numbers and labels of withheld callers, such as `anonymous`,
  `unknown` or `restricted`, are skipped. So are the numbers Twilio sends for
  hidden callers, such as `+266696687`. If several leads match, the most
  recent is used and a warning is logged.

Matching only **links** an existing lead; it never creates one. Creation is the
job of the auto-create rules above (or manual creation from the call form).

A lead created from an inbound message has no salesperson, so every salesperson
of the company can see it. To assign one, set `user_id` in the default values of the message
route.

## Working with leads and calls in the UI

- **Lead form** — a **Calls** stat button (phone icon) shows the number of
  linked calls and opens the filtered call list. Merging leads moves their
  calls and messages to the remaining lead, except calls routed to another
  company.
  **Mobile** appears on the form when it is filled.
- **Lead search** — the CRM leads filter gains **Phone** and **Mobile** search
  fields.
- **Call form** — a **Lead** button creates or links a lead (reusing an existing
  match when one is found) for users with Sales access, and a **CRM** tab
  shows the linked **Lead** and **Source** with an **Unlink** button. Later
  events of an unlinked call do not link or create a lead. The **Lead** button
  then opens a new one. Opportunities created from other forms opened from the
  call, such as the contact, do not take the call.
- **Call list** — a **Lead** column (shown by default) and an optional
  **Source** column (hidden by default).

## Call summaries to the lead chatter

When core transcription/summarization is enabled (the **Register Summary**
setting) and a call has both a summary and a linked lead, the summary is posted
to that lead's chatter automatically. This is driven by a constraint on the
call's `summary` field, so it fires as soon as the summary is written.

Automatic matching runs in the current company before the call log is posted,
even if the first event arrives at hangup. The Calls button counts only calls
the current user can open.
Creating a linked record requires access to the call and preserves an existing link.

## Company-specific routes

A call assigned to a routing company searches for an open lead within
that company. A newer shared lead for the same number does not take
priority. New leads and opportunities use the routing company even for
an unknown caller. A configured salesperson outside that company is
omitted. For a manual link, choose a lead in the company of the call.
Calls without a routing company keep the existing lookup and defaults.
