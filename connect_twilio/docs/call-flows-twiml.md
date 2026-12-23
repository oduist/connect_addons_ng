# Call Flows & TwiML Apps

Twilio call handling in Connect comes in two layers: **Call Flows** (managed IVR
menus rendered as TwiML `<Gather>`) and **TwiML Apps** (arbitrary voice logic).

## Call Flows (IVR)

Manage under **Connect ▸ Twilio ▸ Call Flows** (`connect.twilio.callflow`).

A call flow plays a prompt and gathers a caller response (DTMF and/or speech),
then routes to an extension based on the choice.

![New Call Flow form](images/callflow-form.png)

*A call flow: prompt language and voice, gather/record toggles, ring users and an
optional voicemail fallback.*

| Field | Description |
|-------|-------------|
| **Name** | Call-flow label. |
| **Extension** | The `connect.twilio.exten` that points at this flow — created manually with the **Extension** stat button on the form, not automatically. |
| **Language** | BCP-47 language for the `<Say>` prompt (e.g. `en-US`). |
| **Voice** | Twilio voice used to read the prompt. |
| **Gather config** | Input type (DTMF/speech), number of digits, timeout, etc. |
| **Choices** | One row per menu option: **digits**, target **extension**, optional **speech** hint. |
| **Ring Users** | Users to ring for a "reception"-style flow. |
| **Record Calls** (`record_calls`) | Record the calls this flow delivers. |
| **Voicemail** | Optional voicemail fallback. |

### How it runs

1. The flow renders a TwiML `<Gather>` wrapping a `<Say>` prompt. The gather's
   action URL points at `/twilio/webhook/callflow/<id>/gather`.
2. Twilio collects the caller's DTMF/speech and POSTs it back.
3. `gather_action()` matches the input against the configured **choices** and
   routes the call to the corresponding extension.

!!! note "Language list is duplicated by design"
    The BCP-47 language selection is intentionally copied across the Twilio,
    FreeSWITCH and Telnyx call flows and core `connect.user` (ADR-031/ADR-037).
    There is no shared mixin — a change to the list must be applied to every copy
    in the same commit.

## TwiML Applications

Manage under **Connect ▸ Twilio ▸ TwiML Apps** (`connect.twilio.twiml`). A TwiML
app is a reusable voice application you can attach to a number, an extension, a
SIP domain, or a user.

| Code Type | Field | Description |
|-----------|-------|-------------|
| **TwiML** | `twiml` | Raw TwiML XML, rendered as a Jinja2 template. |
| **TwiPy** | `twipy` | Python code that programmatically builds and returns TwiML. |
| **Model Method** | `model` + `method` | Calls a public routing method with explicit `request` and `params` parameters. Check any custom handlers before upgrading. |

![New TwiML application form](images/twiml-form.png)

*A TwiML application. The code type selects raw TwiML, TwiPy (Python) or a model
method.*

Other fields: **Name**, **Description**, computed **Voice URL / Voice Fallback
URL / Voice Status URL**, **SID** (Twilio Application SID), and an associated
**Extension**.

### Publish or link an application

Configure webhook verification before publication. Linking is read-only
in Twilio. Restrict TwiPy editing to trusted administrators. Saving checks
the Python syntax and does not run the script.

1. Under **Twilio → Settings → TwiML Apps**, use **List Applications**.
   The report shows up to 200 applications. Narrow the results by exact
   name or paste an Application SID into **Link or Open**.
2. Linking an existing AP identifier only creates a local reference.
   A linked application can supply a Voice SDK Application SID only
   within the same account. Odoo
   skips it during sync and rejects local calls to its unpublished route.
   Twilio does not return the code running on an external server.
3. To take ownership, save the previous Twilio settings for rollback and
   prepare the local route first. The initial local template rejects calls.
   Select **Compare with Twilio** and check the proposed destinations.
   External URL paths and query strings are hidden. **Publish to Twilio**
   checks for changes again and makes Odoo responsible for the app.
4. To create a local draft, switch off **Auto-sync managed changes**
   before creating it. Save once to display the final callback URLs.
   With automatic sync and an account configured,
   creating an app publishes it. Managed app names and publication options
   sync on edit. Changes to the local template or description require no
   API call. Account preview and import leave all applications unchanged.
5. SMS routing, caller name lookup and public application connections
   stay unchanged unless you select them. Caller lookup can incur fees.
   Turning off **Route messages through Connect** leaves the current
   remote SMS URLs in place. Restore the earlier URLs in Twilio if needed.
6. **Detach SID** preserves the remote application and excludes the local
   copy from sync. **Delete from Twilio** permanently removes a managed
   application after a comparison and a dependency check. Check external
   SDK clients and other integrations separately. Local deletion never
   sends a remote delete.

The local webhook is `/twilio/webhook/twiml/<id>`. Use **Extension** on
a published app to add it to the dial plan. After an uncertain API result,
check the [Applications list](https://www.twilio.com/docs/usage/api/applications)
before retrying a create operation.

!!! warning "TwiPy runs server-side Python"
    The **TwiPy** code type executes Python (`exec`) to generate TwiML. Only
    Connect Administrators can edit TwiML apps (`connect.group_admin` has full
    CRUD; the Connect User group has read-only access). Treat TwiPy code as
    trusted server code and review it accordingly.

## Default TwiML data

The module ships default TwiML in `data/twiml.xml`. The `voice_call_request`
WhatsApp content template (in `data/whatsapp_templates.xml`) is used for voice
call consent requests.

## Try the contact's salesperson before the IVR

On a call flow, enable **Ring contact manager first** and set a timeout
from 5 to 60 seconds (default 15). Clear **Manager prompt** to skip the
announcement. For a unique incoming phone match, Connect tries the active
salesperson's first enabled browser or SIP endpoint. For unidentified or
shared numbers, missing agents or disabled verification, the normal IVR
runs immediately. Busy, failed and unanswered attempts return to that IVR
once. An answered or canceled call ends the route.
