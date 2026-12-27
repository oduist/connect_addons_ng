# Reception, Customer Support and queue audio

These actions are for **Connect Admin**. They use the API key saved on
the Odoo server. A menu entry does not grant an ElevenLabs product or
subscription. Start with a read and check the account permissions before
planning any change.

An API key that lists agents may still receive **HTTP 403** for another
product. Check reseller permissions for Reception, workspace access for
Customer Support and the Studio subscription for narration projects.
For **HTTP 402**, check the plan and credits for that feature, including
asynchronous speech generation. Neither response triggers a retry.

## Reception

1. Select the Odoo company. An administrator with Odoo Settings access
   opens **Connect → ElevenLabs → Configuration → Settings → Reception**
   and saves that company's customer workspace ID. Reception requires
   reseller access. The customer ID and the reseller's own workspace ID
   serve different purposes.
2. Open **ElevenLabs → Reception** and run **Get business profile and
   currency**. Check the displayed target, business name, currency and
   opening hours. Odoo supplies the customer workspace with every request.
3. Choose a list such as products, services, locations, staff,
   receptionists or conversations. Select an entry to prepare a new
   request. A list selection sends nothing. Check **Full API response**
   for details. Use **Next page** when the provider supplies a cursor.
4. Use **Review request** for changes. Compare the company, workspace,
   resource IDs and fields. Confirming a service update can affect existing
   bookings. Assigning a number may acquire a new number at a cost.
5. For a counted item, open the product and select **Set stock** for the
   relevant location. Check the previous quantity and enter the new one.
   If a customer order changed the quantity, read the item again. Use
   **Adjust stock by location** to add or subtract units. These actions
   affect Reception stock only. They create no Odoo inventory movements.

With ElevenLabs Sales installed, open the product or variant in Odoo and
choose **Actions → Prepare ElevenLabs Reception listing**. Check the
customer-facing description and list price. Prices are compared in the
current company's currency. New listings start inactive, goods start with
ordering off and services start in quote mode. Set appointment durations
in Reception before using fixed-price scheduling.

Use **Configuration → API catalog** for additional actions. Choose
**Reception reseller** for onboarding, subscriptions, invoices and
usage across customer accounts. This requires both Settings access and
**Manage reseller accounts** for the active company. Leave it off when
managing a single front desk. **Workspace & limits** covers access audits,
members, groups, sharing and usage limits. Review the financial and
access consequences before confirming. Bulk invitations, bulk changes
and removals without verifiable ownership are restricted to server code.

## Customer Support

Open **ElevenLabs → Customer Support**. Filter the list by requester, SLA,
priority or status and select an entry. Review access to the full ticket
before loading the discussion. Follow-up actions prepare a reply or a
status change. **Internal** keeps a note within the team. **Public** can
notify the customer. Check recipients and confirm each action separately.
Editing a recipient, message or visibility clears the recipient confirmation.

To prepare a new ticket, open the customer's contact and choose
**Actions → Prepare ElevenLabs support ticket**. Verify the email address
and complete the subject and description. The requester can also be an
ElevenLabs user ID or a Slack team and user ID. Switching the requester
type clears the previous details. Odoo submits as a human agent.
The catalog also manages tags, SLA policies and the requester directory.
Slack synchronization affects the workspace's requester directory.

With ElevenLabs Helpdesk installed, select **Prepare a Helpdesk ticket**
after reading a remote ticket. Check the team and customer before saving
the draft. Enter the returned support ticket ID on an existing Odoo ticket
to link it instead. **Actions → ElevenLabs Customer Support** opens a
linked ticket request or prepares a new request for an unlinked ticket.
Messages and followers are never copied automatically.

## Music on Hold

Open **Music on Hold** or **Agent → Channels → Prepare hold music**.
Describe an instrumental style and choose 3 to 180 seconds. The
[composition API](https://elevenlabs.io/docs/api-reference/music/compose)
can consume credits. Confirm the request once. Listen and download the
MP3 before leaving the screen. The preview stays in the browser.

- **ElevenAgents** — choose **Prepare upload to agent**. Verify the agent ID
  and file. **Change file** lets you select a different clip before uploading.
  Review and confirm the replacement separately. The clip loops
  in the [concurrency queue](https://elevenlabs.io/docs/eleven-agents/guides/call-queueing)
  when callers are waiting for an available agent slot.
- **FreeSWITCH** — choose **Download FreeSWITCH WAV (8 kHz)**. Your browser
  converts the same clip to mono 16-bit PCM locally. Put the file in a
  persistent directory readable by FreeSWITCH and set the queue's **Music
  on Hold** to the path visible inside FreeSWITCH. The download does not
  deploy files, change the global hold source or modify a queue.

## Narration and dubbing

Use **Narration and dubbing** to manage spoken manuals, chapters, snapshots
and Audio Native portal content. Use asynchronous speech generation for
a longer narration and check its progress by generation ID. For an
existing recording, select **Dubbing & localization**, upload an authorized
file or enter one HTTPS source, then review the project and language costs.
Creating a [dubbing project](https://elevenlabs.io/docs/api-reference/dubbing/create-project)
can charge for the first language immediately. Keep its ID, check progress,
review segments and regenerate only the sections you intend to change.
The catalog handles files and responses up to 32 MiB. A watermark check
reports what the provider detected. It cannot establish the speaker's identity.

A timeout leaves the outcome uncertain. Check the provider before another
submission. See [API catalog recovery](api-catalog.md#recovery).
