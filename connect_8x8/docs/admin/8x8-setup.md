# 8x8 Integration Setup

`connect_8x8` connects Odoo to the **8x8 CPaaS** platform (formerly
Wavecell): programmable voice (inbound call routing, IVR menus, ring groups,
click-to-call) and SMS. It talks to the 8x8 REST APIs with a Bearer API key
and receives 8x8 webhooks.

!!! note "What 8x8 CPaaS can and cannot do"
    8x8 CPaaS has **no browser or SIP phone** for agents (its Voice SDK is
    mobile-only). Users are reached on an ordinary phone number: an incoming
    call is bridged to that number, and click-to-call first rings it and then
    connects the destination. 8x8 also has **no voicemail recording** and no
    hosted recordings: call recording is possible only after 8x8 enables it on
    your account and pushes the files to your own S3 bucket or SFTP server.

## Prerequisites

- An 8x8 Connect account ([connect.8x8.com](https://connect.8x8.com))
- An **API key** — 8x8 Connect → *Developer* → *API Keys*
- A **voice subaccount** with at least one virtual number allocated by the 8x8
  team, and the caller IDs you plan to use whitelisted by your account manager
- Optionally an **SMS subaccount** (SMS and voice use different subaccounts)
  and the 8x8 **account ID** if you want Odoo to register the SMS webhooks
- A public **HTTPS** API URL on the Connect general settings (8x8 posts
  webhooks to it)

## Account Configuration

Navigate to **Connect > 8x8 > Configuration > Settings**.

1. Enter the **API Key** and the **Voice Subaccount** ID. Add the **SMS
   Subaccount** and **Account ID** to enable messaging.
2. Pick the **System Voice**: the 8x8 speech profile used for every prompt that
   has no voice of its own (for example `en-GB-Emma`). The list of profiles
   available on your subaccount appears after the first sync.
3. Choose the **Bridged Leg Caller ID**. By default a user sees the dialled 8x8
   number when an incoming call is connected to their phone; choose *The
   caller's number* only after 8x8 whitelisted caller-ID pass-through on your
   account, otherwise 8x8 rejects the leg (`-2008`).
4. Click **SYNC 8X8 ACCOUNT**. The sync:
    - imports the subaccount virtual numbers into **Numbers** and **Outgoing
      Caller IDs** (the first number becomes the default caller ID);
    - fetches the speech profiles;
    - registers the four voice webhooks (VCA, VCS, VSS, VRU) on the voice
      subaccount and, when the account ID and SMS subaccount are set, the SMS
      inbound (MO) and delivery-receipt (DR) webhooks.

The *Development* tab (debug mode) shows the webhook token, lets you rotate it
and override the regional API hosts. The SMS host is regional:
`https://sms.8x8.com` (Asia Pacific, default), `https://sms.8x8.uk` (Europe),
`https://sms.us.8x8.com` (North America), `https://sms.8x8.id` (Indonesia).
Enter it with `https://`.

## Webhooks

8x8 does not sign webhooks. Every webhook URL registered by Odoo carries a
shared token (`?token=`) and the same token is stored on the 8x8 side as the
webhook authentication header (`Bearer <token>`); Odoo accepts either. The
token is generated on installation; regenerate it from the *Development* tab
and sync again if it leaks. Keep **Verify 8x8 Requests** enabled.

To configure the webhooks by hand (for example SMS webhooks without the account
ID), paste the URLs shown in the settings form into 8x8 Connect:

| Odoo route | 8x8 webhook |
|---|---|
| `/8x8/webhook/voice/action` | Voice Call Action (VCA) — answers each request with the next callflow |
| `/8x8/webhook/voice/status` | Voice Call Status (VCS) — live leg events |
| `/8x8/webhook/voice/summary` | Voice Session Summary (VSS) — final outcome of every session |
| `/8x8/webhook/voice/recording` | Voice Recording Uploaded (VRU) |
| `/8x8/webhook/sms/inbound` | SMS inbound messages (MO) |
| `/8x8/webhook/sms/status` | SMS delivery receipts (DR) |

The call history is built from VCS and VSS. Without VCS the history is still
complete, but live events (ringing, desktop notifications) are missing. Odoo
also needs VCS to see that a user answered. Without it, a ring group rings the
next user after an answered call.

!!! tip "Firewall"
    8x8 publishes the source IP addresses of its voice webhooks on
    developer.8x8.com; allowlist them on your reverse proxy for an additional
    control.

## Users

Open **Connect > Users** and, on the **8x8 Phone** tab of each user, enter the
**Phone Number** (E.164, for example `+15551234567`) 8x8 dials to reach them.
Set the **8x8 Outgoing CallerID** the user presents on click-to-call (the
default caller ID is used when empty). Give each user an **8x8 Extension**
with the header button: extensions are the targets of IVR choices and can be
dialled from the call widget.

When several telephony modules are installed, select **8x8** as the user's
*Click-to-call Provider* and *Messaging Provider*.

A user's **Voice** applies to the greeting when it is an 8x8 speech profile.
Otherwise callers hear the system voice.

The core **Record Calls** flag asks 8x8 to record the calls of that user; it
has no effect until recording is enabled on your 8x8 account (see below). The
core voicemail settings are ignored by 8x8.

## Numbers and routing

**Connect > 8x8 > Numbers** lists the virtual numbers. Set a **Destination**
on each one:

- **User** — the call is connected to the user's 8x8 phone number, after the
  user's greeting message if any. An archived user or a disabled 8x8 phone is
  not called: the caller hears that the person is not available.
- **CallFlow** — an IVR menu and/or a ring group (below).
- **Callflow Script** — a hand-written callflow (below).

A number without destination answers *Number not configured*. Numbers may
also be reached through an extension carrying the full number, with or without the
plus.

### Call flows

**Connect > 8x8 > Call Flows**. With **Gather Input** enabled the prompt is
spoken and the caller's digits are matched against the **Choices**, each
pointing at an extension; a wrong input replays the menu up to three times.
When no digits are entered (or after the third wrong input) the **Ring Users**
are rung **one after another** on their 8x8 phone numbers, in the listed
order. The ring time per user is set by 8x8 (no timeout parameter exists).
An unanswered call ends with a spoken notice.

**Record Calls** on a call flow records the bridged conversations.

### Callflow scripts

**Connect > 8x8 > Callflow Scripts** hold raw 8x8 callflows for cases the
call-flow form does not cover. A script is either a Jinja2-templated JSON
array of actions (`say`, `playFile`, `sayAndCapture`, `makeCall`, `hangup`;
the webhook payload fields such as `source` and `destination` are available
as variables), Python code building a `Callflow` object, or a
`model.method` reference. A `say` without `voiceProfile` gets the system
voice. Only Connect administrators can read the Python code and the
`model.method` reference. Saving a script checks its syntax without running it.
The extension form previews only JSON scripts.

## Click-to-call

Click-to-call posts a two-leg callflow to 8x8: 8x8 dials the user's 8x8 phone
number with the user's caller ID, and once the user answers it dials the
destination and bridges both legs. A national number uses the country of the
contact, or of your company. Internal calls to an extension ring the
phone number of the user behind it.

## Call recording

1. Ask your 8x8 account manager to enable call recording on the voice
   subaccount.
2. Create a **recording push configuration** (S3 bucket or SFTP server) on the
   subaccount with the 8x8 `recording-push-config` API: 8x8 uploads the audio
   there, Odoo never receives the file from 8x8 directly.
3. Enable **Record Calls** on users or call flows.

After each recorded session Odoo asks 8x8 for the recording status (the VRU
webhook triggers it immediately, a cron retries every two minutes for
sessions still processing) and creates a **Recording** with the external file
URL. When that URL is publicly readable (for example a public or presigned S3
object) Odoo downloads the audio into an attachment so it can be played and
transcribed; otherwise only the link is kept. An interrupted download is
tried again before Odoo keeps only the link.

## SMS

If you use more than one messaging provider, choose **8x8** on the
employee's Connect user. The SMS composer shows the 8x8 default sender
and the numbers that employee can read when 8x8 is selected.

Enter the **SMS Subaccount** and sync. Set the **Default SMS Sender**: an
alphanumeric sender ID such as `MyCompany` (up to 11 characters, where the
destination country allows it) or one of your numbers. Outgoing messages are
sent from the user's 8x8 outgoing caller ID, else that default sender, else
the default caller ID, through the SMS API; delivery
receipts update the message status. Inbound messages on your numbers create
`connect.message` records and are posted to the chatter of the partner (or of
the record configured under **Connect > 8x8 > Messages > Message
Configuration**). When several contacts share a number, a reply belongs to
the contact your last message was sent to. A message written from the Messages
list continues on the record linked to the message you opened, or on its contact.

Only users with a Connect role can send messages, and from a record only when
they can read it. **Retry** on a failed, undelivered or rejected message sends
it again.

## Troubleshooting

- **Call ends with "Session error" / `-2008`** — the source number of a leg is
  not whitelisted at 8x8. Use a subaccount virtual number as caller ID, or ask
  8x8 to whitelist the number.
- **`-1002` Speech profile invalid** — the system voice or a call-flow voice is
  not a speech profile of your subaccount; pick one from the list shown after a
  sync.
- **No calls in the history** — check that the VSS webhook is registered
  (Settings → *Last Registration*) and that the API URL is public HTTPS.
- Enable **Debug Mode** in the Connect general settings to log every webhook
  payload and rendered callflow under Connect → Configuration → Debug.
