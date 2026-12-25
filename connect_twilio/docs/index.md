# Twilio for Odoo

Use Twilio in Connect to answer calls in the browser or on a SIP phone,
route callers to a team and exchange SMS, MMS, WhatsApp and RCS messages.
Open **Connect → Calls** for call history or **Connect → Twilio → Messages
→ Messages** for delivery status, replies and attachments.

## Working with customers

- [Manage a call](user/voice-controls.md). Follow a caller in your queue,
  consult a colleague before a transfer, read live captions and check a
  completed call's audio quality and cost.
- [Send and check messages](user/messages.md). Send a file, request permission
  to call on WhatsApp, check which channel delivered an RCS message and
  handle an opt-out.

Operators can read their assigned queues and queue history. They can open
a conference while they participate in it. Operators see delivery restrictions and provider
status on the message itself. Administrators manage sender pools, consent
records and event logs.

## Set up the first route

1. [Install the module](installation.md) and its Python dependency. Open
   **Connect → Twilio → Configuration → Settings** as a Connect administrator.
2. [Connect the account](configuration.md). Choose the region, enter the
   credentials for the features you need and preview the account. Review
   **Import** before bringing numbers and senders into Odoo.
3. [Check webhooks and signatures](webhooks-security.md). Odoo needs a
   public HTTPS address for Twilio callbacks.
4. For calls, [set up a phone](users-and-sip.md) and [choose where the
   number rings](numbers-and-routing.md). For messages, [choose a sender
   and an incoming destination](messaging.md).
5. [Compare the route](configuration.md#publish-a-route) before publishing.
   Importing a number leaves its Twilio callbacks unchanged. If it already
   points to Connect, changing its Odoo destination affects the next call.

![Twilio menu in Connect with call routing, messaging, live voice and configuration](images/twilio-menu.png)

*The examples use Odoo 19 and sample data. Your menu depends on your
Connect role and installed modules.*

## Calls and numbers

| Task | Where to start |
| --- | --- |
| Buy, port, link or release a number and check registration requirements | [Number orders](admin/number-orders.md) |
| Route inbound calls, distribute callers across a queue or set an outbound identity | [Numbers and call routing](numbers-and-routing.md) |
| Build a keypad or speech menu and configure voicemail | [Call flows and TwiML apps](call-flows-twiml.md) |
| Set up browser and SIP phones, credentials and IP access lists | [Users, SIP and web phone](users-and-sip.md) |
| Use an existing carrier for inbound or outbound calls | [BYOC carrier routing](admin/byoc.md) |
| Enable consultations, transfers and supervision | [Conference routing](admin/conferences.md) |
| Control which destinations the account can call | [Voice dialing permissions](admin/dialing-permissions.md) |

## Recordings and call quality

- [Recordings](admin/recordings.md) covers audio tracks, redaction,
  transcription and provider copies.
- [S3 storage](s3-recording-storage.md) explains where recordings are kept.
  Follow [S3 setup](s3-recording-storage-setup.md) to configure the bucket
  and credentials.
- [Live voice](admin/live-voice.md) covers captions during a call and optional
  audio forwarding to an existing receiver.
- [Voice Insights](admin/voice-insights.md) helps diagnose an ended call
  and download quality reports.

## Messaging

| Task | Where to start |
| --- | --- |
| Configure SMS, MMS, WhatsApp, RCS and inbound message routing | [Messaging](messaging.md) |
| Choose senders, maintain a pool and set up automatic fallback | [Messaging Services](admin/messaging-services.md) |
| Prepare rich messages and a text alternative | [Content templates](admin/content.md) |
| Investigate blocked delivery, opt-outs and quiet hours | [Messaging consent](admin/messaging-consent.md) |
| Check a brand, campaign or Toll-Free verification | [US messaging registrations](admin/us-registrations.md) |

## Costs and troubleshooting

- Look up [account rates](admin/pricing.md) before comparing charges with
  [usage reports](admin/usage-reports.md) and setting alerts.
- Use [Event Streams](admin/event-streams.md) to investigate a status
  difference. Use [Bulk Export](admin/bulk-export.md) to compare a day's
  call or message logs with Odoo.
- See [Maintenance](maintenance.md) for scheduled jobs, recovery of missing
  records and troubleshooting.
