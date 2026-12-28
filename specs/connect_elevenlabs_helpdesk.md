# ElevenLabs Helpdesk

All five authenticated POST tools require the conversation’s dynamic
`call_id`. Unknown references are rejected before ticket operations. The
call partner scopes ticket search, fetch, updates and internal notes. A
supplied `partner_id` must match the call partner. It is ignored when the
call has none or when it is the contact of the employee who dialed or, on
outgoing and internal calls, the contact that holds the calling number.
An unregistered caller can only access the unassigned
customer ticket linked directly to their call. Ticket creation retains the calling
number, leaves the phone empty for withheld callers, and
accepts priority 0 through 3. Text inputs are plain text, converted to and
from the HTML description without link references. Team and stage names must resolve uniquely
within the relevant company and team. Requests and ticket contents are
excluded from logs. Re-sync tool definitions and agents on upgrade.

The administrator action on helpdesk.ticket prepares a Customer Support
request or opens get_ticket for the linked elevenlabs_support_id. This
optional unique field is limited to Connect Admin. Existing Helpdesk ACLs
and company rules still apply. A linked ticket is found in every selected
company. The provider read offers a local form with
escaped description, title, priority and ID. The operator must select the
customer and save. No request automatically posts to chatter or imports
messages. The local action extends connect.settings._catalog_local_action.
