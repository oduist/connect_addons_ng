# Helpdesk tools and setup

1. Open **Connect → ElevenLabs → Tools** and choose **Publish tool** for
   each Helpdesk action you need. Check the callback URL and team names.
2. Open the agent, optionally apply **Helpdesk Support Agent**, and add the
   published tools. Select **Review changes**, complete the required tests
   and choose **Publish**. Check initiation under **Review agent webhooks**.
3. On a test call, create a ticket. Verify its team, company and link to
   the call. Confirm that a different caller cannot retrieve that ticket.
4. After upgrading, changing the public address or rotating the agent token,
   publish the affected tools again. Review agent changes separately.

## Caller verification

Odoo accepts JSON POST requests under `/connect_elevenlabs_helpdesk/` with
the `x-elevenlabs-agent-token` header. Each request must include `call_id`
and `channel_sid` from the dynamic variables `sip_connect_call_ref` and
`sip_connect_channel_sid`. Keep the token out of prompts and URLs.

The active call identifies the company and customer. If the call has a
contact, a supplied `partner_id` must match it. Without a contact, Odoo
ignores the supplied ID. It also ignores the contact ID of the employee who
dialed and, on outgoing and internal calls, of the contact that holds the
calling number.
Access expires when the caller hangs up or after 24 hours. If the status of
the caller's own line is unknown, it expires with the call or after post-call
processing.
A caller without a matched contact can create a ticket and
access the unassigned customer ticket linked to that same call. Searching
for an anonymous caller returns an empty list. Odoo ignores contact details
suggested by the agent and uses the verified contact or the call number.
The ticket phone stays empty when the caller hides the number.

## Tool reference

| Tool | Route suffix | Inputs and result |
|---|---|---|
| `helpdesk_create_ticket` | `create_ticket` | Supply `subject`. `description` and `priority` are optional. Optional `team_name` must identify one available team. Returns the ticket ID, number and name. |
| `helpdesk_search_tickets` | `search_tickets` | Set the boolean `only_open` to exclude folded stages. Returns up to ten recent tickets for this contact. |
| `helpdesk_fetch_ticket` | `fetch_ticket` | Supply `ticket_id` to retrieve ticket details, contact, team, assignee, priority and stage. |
| `helpdesk_update_ticket` | `update_ticket` | Supply `ticket_id` and at least one of `subject`, `description`, `priority` or `stage_name`. A new description replaces the current one. The stage must be unambiguous and available to the team. |
| `helpdesk_ticket_activity` | `ticket_activity` | Supply `ticket_id` and `note` to add an internal note. |

Text inputs are plain text and descriptions are returned as plain text.
The addresses behind images and linked words are left out.
Adjust the stage names in the agent prompt if your teams use other stages.
For creation and updates, priority is a digit from 0 to 3. If creation
times out, check Helpdesk before submitting again.

## Permissions

The controller performs the operation with elevated rights after verifying
the token, call and customer. The separate `connect.group_webhook` access
rules allow ticket creation, reading and updates, and read access to teams
and stages. This add-on adds no permissions to regular Connect users.

## Link a Customer Support ticket

A Connect administrator with Helpdesk access can enter the **ElevenLabs
support ticket ID** on a ticket. Choose **Actions → ElevenLabs Customer
Support** to open its provider request. Without an ID this prepares a new
request from the customer email, subject, description and priority. Check
the draft before confirming, then save the returned ID on the original
ticket. To bring a remote ticket into Odoo, read it in Customer Support and
choose **Prepare a Helpdesk ticket**. Check the team and customer and save
the draft. Existing links open the corresponding readable ticket. The
customer, followers and private discussion are never inferred from the
remote ticket.
