# Users, SIP & Web Phone

Twilio adds a **Twilio phone** section to each PBX user (**Connect ▸ Users**) and
introduces SIP domains that host the user credentials.

## SIP Domains

Open **Connect → Twilio → SIP Domains**. Connect requires a domain and a
unique alphanumeric username when you enable either the SIP phone or the
browser phone. The browser phone uses the Voice SDK. Only SIP devices
need a SIP registration password.

| Field | Description |
|-------|-------------|
| **Subdomain** | Custom subdomain — `mycompany` becomes `mycompany.sip.twilio.com`. |
| **Friendly name** | Human-readable label. |
| **Application** | Voice handler for the domain. New domains use **SIP Domain Calls** by default. |
| **Delete Protection** | Guard against accidental deletion. |
| **Edge domains** | Computed edge-specific SIP hostnames. |

![Service desk SIP domain draft with the default application and edge hostnames](images/domain-form.png)

Save the domain as a local draft. For an existing domain enter its **SD**
identifier and click **Link existing domain**. The account and hostname
must match. REGISTER and INVITE must share exactly one credential list.
Connect links matching enabled employees by username without changing
passwords. Resolve inconsistent mappings in Twilio first.

A domain from an older Connect release has an **SD** identifier but no
confirmed account. Click **Link existing domain** once after the upgrade, before
switching to another Twilio account or reviewing SIP access.

For a new domain, configure verified callbacks and enable **Allow routing
changes in Twilio** under **Settings → Routing**. Use **Create in Twilio**
to create the domain, a credential list and two mappings. No employee or
regional route is created. If a step times out, inspect Twilio and finish
any missing mappings before linking the result. Do not retry blindly.
Use **Routing** to compare and publish later callback or regional changes.

Removing the local domain leaves the remote domain in place. **Retire in
Twilio** is restricted to domains created by this version of Connect.
Unassign employees, verify the list is empty and turn off deletion
protection. The action removes both mappings and the domain. The empty
list remains unless explicitly selected for cleanup in an account with
no other SIP domain or trunk. Keep a record of the identifiers first.

### Review SIP access

On a linked **SIP Domain**, choose **Inspect lists and mappings** and click
**Review SIP access**. Verify the employee credential list on both REGISTER
and INVITE. The review also shows the account's credential lists and the IP
lists associated with calls. No phone password is requested or displayed.

To grant or remove calling access, select one secondary credential list (CL)
or IP access list (AL) by SID. Check the effect on other applications,
acknowledge it and review again. A new credential list allows its members
to place calls. A change to IP ranges can prevent phones from connecting
or broaden access. The primary list cannot be detached. To change only
its display name, choose **Rename employee list**. Renaming a shared list
affects other applications and can prevent its automatic cleanup later.

Enable both **Allow routing changes in Twilio** and **Allow SIP list and
mapping changes** in **Settings → Routing**, with webhook verification
configured, to use **Apply SIP change**. The same administrator must confirm
within 15 minutes. Check the result after confirmation. An unconfirmed
outcome requires inspection in Twilio before attempting another change.
If Twilio rejects the change, Connect shows the error code and keeps your
entries for a correction.

Leave **Use direct domain mappings** off unless an existing deployment
uses the older domain-level endpoints. Check their availability in that
account first. A change uses one API path only. The compatibility option
is cleared after application.

### Manage SIP IP access lists

In **Twilio → SIP IP access lists**, click **New**. Use **Find lists** and
**Load from Twilio** with a specific AL identifier for an existing list.
A load replaces your draft with the verified remote list and its members.
For a new list, give it a name and a change reference. Choose **Review
change**, inspect the scope and click **Apply to Twilio**. Publication
uses the same settings and callback checks as SIP domain access.

Add or edit one IPv4 host or CIDR range at a time. Use a network boundary
such as 192.0.2.0/28. A single host uses /32. The review shows the address
count and affected SIP domains and trunks. Check every consumer before
confirming. An address change affects every associated endpoint.
Read access to these resources in Twilio is needed to verify the impact.

![An existing office network and a proposed backup gateway in a SIP IP access list](images/sip-access-list.png)

*Check the proposed IP range and the list of affected resources before applying the change.*

To stop using a list on a particular domain, remove the mapping on the
domain. An attached list cannot lose its last entry. Only an empty,
unattached list created by Connect can be deleted in Twilio. A local
deletion has no remote effect. If a change is unconfirmed, check Twilio
and reload the list. When creation timed out, identify the exact AL SID
in Twilio. Never repeat a creation just because the name was not found.

## Per-user telephony setup

Open **Connect → Users**, choose the employee and select **Twilio Phone**.

![Service Desk user with extension 101 and SIP enabled on the Twilio Phone tab](images/user-twilio-tab.png)

*This user has a SIP phone. Set the priority and ring timeout for each enabled device. Mobile forwarding is optional.*

### Extension

Give every PBX user an extension: open the user and press the **Twilio
Extension** button, then enter the number (100, 101, ...). Nothing assigns one
automatically — creating a user does **not** create an extension.

The extension is what colleagues dial to reach the user, and it is the caller
ID the user's own calls present — the number that shows on the callee's phone
and in the call history. A user without one falls back to their own outgoing
caller ID, then the default outgoing caller ID, and only then to their client
identity (ADR-058).

### Web phone (Twilio Client)

| Field | Description |
|-------|-------------|
| **Web Phone Enabled** (`client_enabled`) | Allow this user to make/receive calls in the browser. Default: **on only when Twilio is the sole telephony module installed**; enable per user in multi-provider databases. |
| **Web Phone Priority** (`client_priority`) | Ring order across channels: `1` = first, `2` = second. |
| **Web Phone Ring Timeout** (`client_ring_timeout`) | Seconds to ring before falling through to the next channel. |

A browser can place calls once the TwiML application of its domain is
published. Open **Connect → Twilio → TwiML Apps → SIP Domain Calls**, choose
**Publish to Twilio** once and reload the user's page. This needs the public
HTTPS URL and [verified webhooks](webhooks-security.md#signature-validation).
Until then the phone registers and rings, but refuses to dial. A SIP phone
does not need this step.

### SIP phone

| Field | Description |
|-------|-------------|
| **SIP Phone Enabled** (`sip_enabled`) | Allow this user to register a hardware/software SIP phone. |
| **SIP Priority** (`sip_priority`) | Ring order (`1`/`2`). |
| **SIP Ring Timeout** (`sip_ring_timeout`) | Seconds to ring the SIP phone. |

### SIP credentials

| Field | Description |
|-------|-------------|
| **Username** | Alphanumeric PBX username, **unique**. It cannot be changed once saved. Required only when the SIP phone or web phone is enabled — a user with no Twilio phone may leave it empty (relevant when several providers are co-installed). |
| **Domain** | SIP domain for this user (`connect.twilio.domain`). Same conditional requirement as Username. |
| **Password** | Use 12 or more characters, uppercase and lowercase letters and a digit. |
| **SIP URI** (`connect_uri`) | Computed `username@subdomain.sip.twilio.com`, or the edge-specific host (`username@subdomain.sip.<edge>.twilio.com`) when the user's **Edge** is not Global Low-latency Roaming. |

Enable SIP and save. For an existing username use **Link existing
credential**. For a new credential enable **Auto-sync managed changes**
in Twilio settings, then save an individual password. Saving a new password
on a linked employee updates the credential in Twilio. This can affect any
other phone sharing it. Connect retains only a mask.

Use **Remove credential in Twilio** before deleting an employee with a
Connect-created credential. If it was already deleted in the Twilio Console,
the same action clears the link in Odoo. Imported and legacy credentials stay in
Twilio on local removal. Revoke them separately in Twilio during offboarding.

After switching to another Twilio account, select a **Domain** of the new
account on each SIP employee and save. Connect forgets the old credential
without contacting Twilio. Link or create a credential in the new account, then
revoke the old one in the previous account.

Create the user's [extension](#extension) separately.

### Voicemail prompt template

The shared **Voicemail Prompt** can read record fields, for example
`{{ user.name }}`. It cannot call methods. Replace a method call in an
existing prompt with a field or plain text before upgrading, or the
prompt is skipped. The caller still hears the tone and can leave a message.

### Other per-user fields

These sit in the user's **User Info** and **Call Settings** groups, not on the
Twilio Phone tab:

| Field | Description |
|-------|-------------|
| **TwiML Application** (`application`) | Override the domain-level TwiML app for this specific user. |
| **Outgoing Caller ID** (`twilio_outgoing_callerid`) | The caller ID this user presents on outbound external calls; falls back to the global default caller ID. |
| **WhatsApp Sender** (`whatsapp_sender_id`) | WhatsApp number assigned to this user. |
| **Edge** (`twilio_edge`) | Preferred Twilio edge for this user (web phone and edge-specific SIP URI). |
| **Extension** (`twilio_exten`) | The user's internal extension — created manually with the **Twilio Extension** button, never automatically. |

## Using the web phone

Select **Oduist** in the idle phone header to open the product card.
If **Documentation** is available, select it to hide the phone and
open the Connect guides.

Open the phone with the handset button in the systray. The dot next to
*Connect* in the header is green when the browser is registered with Twilio,
and the extension beside it is your own. Once a call is live the header says so
and starts a timer, and the tabs step aside until the call ends.

The phone follows Odoo's own colour scheme: switch the backend to dark mode and
the panel goes dark with it. There is no separate setting.

Drag the panel by its header to move it. It cannot be dragged off the screen,
and if you make the browser window smaller it comes back inside on its own —
the header, and with it the hang-up button, is always reachable.

The active tab is underlined below the header.

| Tab | What it holds |
|-----|---------------|
| **Keypad** | The dial field and keys. Type a name, a number or an extension. |
| **Recent** | Your calls, newest first, grouped by **Today**, **Yesterday**, then by date. |
| **Favourites** | Speed dial, as a grid. |

### Dialling

Press the keys, or just type. The two behave differently on purpose:

- **Pressing the keys** keeps the keypad on screen and names the number
  underneath it as soon as it matches a contact or a colleague.
- **Typing on your keyboard** searches, and the matches take the keypad's
  place — **Colleagues** (reached on their extension) above **Customers**
  (reached on their number). For a number or extension, select **Call** or
  press <kbd>Enter</kbd> even when no contact matches. A name is only a
  search: pick a contact to call it.

!!! note "What colleagues can see of each other"
    Any Connect user can look a colleague up by name or extension and dial
    them. A colleague marked **No extension** cannot be called until an
    administrator assigns one. The lookup returns **only a name and an extension** — SIP usernames,
    passwords and SIDs stay visible to Connect administrators alone, and a
    user still cannot open another user's PBX record.

With the dial field empty, select the speaker beside **Call** to mute or
unmute the ringer. When you enter a number, **SMS** and
**WhatsApp** appear on either side of **Call**.

### On a call

The timer and the recording state sit above the call controls, including **Forward**,
**Keypad** (to send touch tones — the field shows the tones as you send them),
**Contact** (opens the contact, or creates one if the number is unknown),
**Mute** and **Record**. Red only ever ends the call.

Forwarding keeps the call on screen: the person you are talking to stays in a
strip along the top while you pick who to hand them to, and **Back to the
call** returns without dropping anything.

Picking someone hands the call straight over and drops you out of it — there is
no announcement first. Colleagues are reached on their extension and anyone
else on their number, exactly as if you had dialled them. If the transfer is
refused, the phone shows the reason and you stay on the call.

### After a call

The panel goes straight back to wherever you were before the call — the keypad,
**Recent** or **Favourites** — so you can carry on. If you were on **Recent**,
the call you have just finished is already in the list.

### Recent

Each row is one call: who it was with, which way it went, what came of it and
how long it lasted. Click the row to call back, the photo to open the call
record, the star to keep the number.

A call that never connected says so in red, and says it **from your side** — the
same call reads differently to the two people on it:

| What happened | You were called | You called |
|---------------|-----------------|------------|
| Nobody picked up | Missed | No answer |
| The other end pressed Decline | Declined | Busy |
| The call was hung up before it connected | Missed | Cancelled |
| The call could not be placed at all | Failed | Failed |

So *Failed* now means what it says: something went wrong. A colleague who was
busy, or who decided not to take your call, is not a failure and no longer
reads as one.

### Favourites

Star a call in **Recent** to keep its number. Starring a colleague keeps the
colleague — their name and their photo — not just the extension. The line under
the grid tells you which number your outgoing calls present to the other end.

!!! note "Safari: click the phone before your first call"
    Safari will not let a web page pick an audio output device until you have
    interacted with the page. Until you click something, the phone falls back
    to your default output — which is usually what you want anyway. Opening the
    phone once after loading Odoo is enough.

## Web phone token

The browser softphone requests a JWT from `connect.user.get_client_token()`,
which is signed with the **API Key SID / Secret** from settings. If web-phone
users cannot register, verify the Account SID and both key fields. During
setup Odoo skips token generation until all three values are available.

The phone renews the token every hour. If Odoo is unreachable at that moment,
the phone tries again every 30 seconds. A reload is not needed.

Alongside the token the call returns your extension and your outgoing caller
ID, which is what the header and the favourites footer display.

## Optional forwarding and SIP auto answer

On the Connect user's **Twilio Phone** tab, enable **Mobile fallback**,
enter an international number with its leading + and choose a ring
timeout of 5–60 seconds (default 25). After the user's enabled SIP and
browser devices, Connect tries this number once before user voicemail.
The extra PSTN leg can incur charges. Use a short timeout to keep the
mobile carrier's voicemail from picking up. This applies to direct user
routing. Ring groups and queue fan-out keep their own routing.

A user or default outgoing caller ID and verified webhooks are required.
The route skips WhatsApp, a number already on the call and local Twilio
numbers. Disable the option to remove the step.

Connect records the mobile leg as that user's device. The user appears
under dialled users and, after answering, as the answering user. The
contact on the call remains the customer who called. The mobile number is
not matched against contacts.

**SIP Auto Answer** requests automatic pickup on the operator's own SIP
device for click-to-call. Enable only on a trusted handset with support
for the X-AUTOANSWER header. Incoming calls ring normally.
