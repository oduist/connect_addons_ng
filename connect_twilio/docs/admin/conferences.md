# Conference routing

A conference keeps the customer's line open while the operator talks to
a colleague or leaves after a handoff. Twilio can charge for each
participant and recording. All switches start off.

On installations with several providers, only lines linked to a Twilio
conference follow the room lifecycle. For example, an Asterisk event
received late keeps its original start time when the core supports it.

## Select the calls

1. Configure the Account SID, Auth Token, public HTTPS address and signed
   requests. The account must be able to add participants. Keep the
   account and verification settings in place throughout a call.
2. Open **Twilio → Configuration → Settings → Conferences** and select **Enable conferences**.
3. For incoming calls, open **Twilio → Numbers**, choose **User** as the
   destination, select an operator and check **Use a conference**. This
   flag alone makes no remote number changes. The route rings one enabled
   Twilio browser or SIP phone in priority order.
   It bypasses the operator's usual follow-me stages and voicemail. Choose
   a test number first. If the operator does not answer, the room closes.
   If a conference cannot start, for example because the operator has no
   enabled phone, the call follows the operator's ordinary route.
4. For external calls initiated from Odoo, enable **External click-to-call**.
   The first call goes to the operator. Connect invites the customer only
   after the operator joins. Set a valid Twilio outbound caller ID.
   Extension and WhatsApp calls, calls placed directly from a device and
   ordinary queues keep their existing routes.
5. Set **Music URL** to an optional public HTTPS audio file without
   credentials or query parameters. Twilio uses it for waiting and hold.
   A blank value uses the provider's default music.

![Conference routing options for external calls, supervisor participation and recording](../images/conference-routing.png)

*Enabling conferences reveals separate controls for outgoing calls, supervision and recording.*

A running two-party Dial call cannot be converted to this mode. Finish
active conferences before switching accounts or disabling the feature.
Keep a second operator with a Twilio user extension available for a transfer test.

## Supervise a call

Enable **Allow supervisor participation** only for authorized use and
follow your organization's notice procedure. A Connect administrator
needs a configured Twilio phone. Open **Twilio → Conferences**, select an
active two-party conversation and choose a mode. Answer on your own phone.

| Mode | Who hears the supervisor |
|---|---|
| Listen | Nobody. The supervisor is muted. |
| Coach Operator | Only the current operator. |
| Join Conversation | Both operator and customer. |

The operator can see the supervisor and mode. Use **Leave Supervision**
before a consultation. One supervisor can participate at a time.
**End Conference** disconnects everyone.

## Recording

The conference setting is independent of ordinary phone recording. Enable
**Record conferences from the start** only after arranging the necessary
notice and consent. The Recording tab offers **Refresh Recording**,
**Pause Recording** and **Resume Recording**. The pause inserts silence.
The recording ends with the conference. A customer on hold cannot hear
the consultation, but the recording can include it. Pause before inviting
a colleague when that discussion should be excluded.

A completed recording attaches to the original call and customer channel.
After a missed event, refresh the recording to retrieve the provider's
metadata. Enable **Allow conference recording removal** only for deliberate
removal of a completed recording. **Delete Twilio Recording** does not
delete the Odoo call, local attachments, summaries or objects in external S3.

## Check an interrupted call

Use **Refresh** to compare live participants and verify the room.
If an invitation is unconfirmed, check the Twilio console before placing a
new call. Connect does not automatically repeat an uncertain invitation.
If a customer remains on hold after a colleague leaves, refresh and check
the remaining participants before resuming. Keep the customer on hold
while any unexpected participant remains. An administrator can end an
orphan room. If the second party never joins and Twilio rejects the room
update, Connect checks the remaining call by SID and ends the waiting leg.
The original call stays in the ledger after the room closes.

See [Conference TwiML](https://www.twilio.com/docs/voice/twiml/conference),
[Participants](https://www.twilio.com/docs/voice/api/conference-participant-resource)
and [Recordings](https://www.twilio.com/docs/voice/api/recording).
