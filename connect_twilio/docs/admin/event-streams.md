# Event Streams

Use **Twilio → Event Streams** to compare asynchronous Twilio deliveries
with the call and message history. The integration uses a dedicated
[POST webhook sink](https://www.twilio.com/docs/events/webhook-quickstart)
in US1. Only a Connect administrator can open its settings or the journal.

## Connect a destination

1. Configure the public HTTPS address, the account and signature
   verification. Pass the original request body and query string through
   the proxy. The destination ends in `/twilio/webhook/streams/<id>`.
2. Create and save a stream. Use a short description without personal
   information. Select **Accept signed events**. This only enables the
   local receiver.
3. Choose **Create webhook sink** and **Review change**. Verify the
   account, full address and label. Enable **Allow Event Streams changes**
   in Twilio settings before using **Apply to Twilio**. Repeat the review
   and confirmation for each change. The same administrator has 15 minutes.
4. Request a test event. Wait for **Last signed test** and refresh the
   form. Validate this test within 15 minutes. Use **Read Twilio** to
   confirm the sink is active. Review the [subscription](https://www.twilio.com/docs/events/event-streams/subscription)
   and the exact list of event types and versions before creating it.
5. Turn off changes after setup. To end deliveries, delete the subscription
   first, then the unused sink. Pausing the local receiver alone causes
   delivery errors at Twilio. A local deletion cannot remove a remote sink.

If Twilio rejects a change, Connect shows the error code and keeps the
current state. If a response is lost, use **Read Twilio**. The destination and the
generated label prefix must still match. Check the console for a changed
address, renamed resource or additional subscription. Never reuse the
destination of another database.

![Event Streams destination with signed events enabled and an event type under review](../images/event-stream.png)

*Check the receiver and schema version before adding an event type.*

## Event selection

| Selection | Version used by the preset |
|---|---|
| [Call progress](https://www.twilio.com/docs/events/event-types/voice/call-progress-event) | Voice.WebhookEvent v2. Request the same progress callbacks when originating the call. |
| [Final call summary](https://www.twilio.com/docs/events/event-types/voice-insights/call-summary) | VoiceInsights.CallSummary v10. Check Voice Insights availability. |
| [Outbound](https://www.twilio.com/docs/events/event-types/messaging/outbound-message) | Messaging.MessageStatus v8 for queued, sent, delivered, read, failed and undelivered |
| [Inbound](https://www.twilio.com/docs/events/event-types/messaging/inbound-message) | Messaging.InboundMessageV1 v8 for received |

Choose **One selected event** to check a single schema or specify an
earlier compatible version. Zero selects the newest version implemented
in Connect. The receiver checks the subscribed version and required
identity fields. Availability can vary per account.

## Investigate a difference

**Twilio → Stream events** shows event time, arrival time, delay in
seconds, provider status and last compared ledger status. Filter for
**Needs review** or **Delayed over a minute**. Use **Compare** for a
fresh local comparison. **Refresh record from Twilio** reads the actual
resource and applies the normal status and access checks. Use the existing
SID recovery workflow if no matching record exists. Check multiple
matches manually. No replay or customer communication is triggered by
an event.

![Stream event comparing a delivered message with a sent status in Odoo](../images/stream-comparison.png)

*This delivery event arrived 76 seconds after it occurred. Compare the message again before refreshing it from Twilio.*

[Duplicates and retries](https://www.twilio.com/docs/events/event-delivery-and-duplication)
are expected. The journal stores identifiers and status information,
without message bodies, phone numbers, request URLs or audio. A job
rechecks missing and different statuses for a day in batches of 500 and
expires up to 5,000 events older than 30 days per run. It runs every
five minutes. A test event has no ledger entry.
