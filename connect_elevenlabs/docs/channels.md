# Channels and outbound campaigns

## Numbers and sessions

Open the linked agent's **Channels** tab. Select Phone or WhatsApp and
load the inventory. Copy the provider's number ID, choose messaging options
if applicable, then explicitly assign it. Detach an existing assignment on
its owner first. Register SIP identifiers on the SIP tab.
Enter the signaling IP networks allowed to reach this agent. An empty
list or a network covering all addresses requires **Allow SIP from any
address**. Keep it off for a restricted trunk. Manage trunks that use
SIP credentials in ElevenLabs. The Odoo form preserves the existing
caller filter, media encryption and header mappings when changing IPs.

With the Twilio bridge, **Twilio ingress** defaults to SIP. Alternatively,
**Register call** asks ElevenLabs for TwiML for the authenticated call and
returns it to Twilio. This requires an active provider channel and the
appropriate number and account permissions. If ElevenLabs rejects the
registration or does not answer within a few seconds, the caller hears
"The assistant is unavailable. Please try again later." and the call ends.
The Connect call history keeps the attempt.

Use **Open session** for a text conversation or a microphone session.
Starting a session uses ElevenLabs credits and may execute the agent's
published webhook tools. Use test data and a dedicated agent. A voice
session requires HTTPS, microphone permission and WebSocket access.
Wait for **Microphone on** before speaking. The browser waits for the
agent's audio settings before sending audio. If you interrupt a reply,
the transcript reflects the corrected response when ElevenLabs supplies it.
Browser sessions have no verified phone customer, order or ticket context.
Mute or end the session with the controls in the session header. If delivery is
uncertain, check the conversation before sending again.

## Before contacting a customer

On the customer's **ElevenLabs** tab, record the permitted channel, a
consent reference and an expiry if applicable. Set the phone number and
time zone. Contacts start blocked. An expired permission, a blocked phone,
a different company, repeated numbers or a mismatched time zone prevent
submission. Confirm the hours, consent and limits appropriate for the
recipients. The default hours are Monday to Friday, 09:00 to 18:00 local time.

Open **Outbound campaigns**. Select a linked agent, the ElevenLabs number
ID, the channel and the permitted recipients. Use Campaign Manager for
new lists and Single contact for one SIP, Twilio, Exotel or WhatsApp
request. WhatsApp needs an approved template and language. Single messages
can take a JSON object with a `components` array. Use the same time zone
for a whole campaign and set it on each recipient. Campaign Manager
uses the selected agent branch and environment. Single requests use
the provider's default agent routing. Outbound requests fill the built-in
prompt variables with the contact's name and time zone. Previous topics,
extensions and call identifiers stay empty.

## Launch and follow up

Preview recipients, local hours, schedule and retry limits. Launch only
after review. The minute job checks permissions again at dispatch.
It also verifies the number with ElevenLabs. An expired WhatsApp token,
a missing outbound SIP trunk or a sender assigned to another agent blocks
the request. Resume requires the original recipients and consent details.
**Edit schedule** returns unsubmitted work to draft. For an active
campaign use Pause, Resume, Stop or Suppress recipient. The provider status
`attention` means that some calls are held back while the others go ahead.
Fix the cause in ElevenLabs, then select Resume. Blocking a contact
in Odoo alone cannot withdraw a request already sent to the provider.
Suppress that recipient in every live campaign as well.

Use **Refresh** to link results by the recipient identifier. If the
connection fails, check ElevenLabs before proceeding. Campaign Manager
can reconcile the exact submission under its original idempotency key.
A single contact with an uncertain result is never retried automatically.
Use **Import existing batches** to track or cancel legacy Batch Calling
jobs. To reschedule an already submitted job, stop it, verify completion
and create a fresh reviewed draft for eligible recipients only.

On a finished legacy batch, **Draft retry for failed contacts** selects
failed recipients with one unambiguous phone match and current permission.
Numbers with any other result in the batch are excluded. Check the
recipients, sender, time zone and calling policy in the new Campaign
Manager draft before previewing it. This action never places a call.
