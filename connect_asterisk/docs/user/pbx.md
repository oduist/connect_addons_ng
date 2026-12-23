# Using Oduist PBX

Open **Connect → Asterisk → Oduist PBX → Extensions** to find a listed
number. Dial it from the web phone or your desk phone.

When you dial an internal number, the journal labels the call **internal**
even if you reach only a menu, voicemail or a call application. A recorded
prompt alone does not count as an employee answer or add talk time.

Calls can continue on desk phones when Odoo is offline. After recovery,
the call history and the phone's recent calls show the original start
times. In the call list, enable **Logged in Odoo** to see when the
delayed entries arrived.

For a new desk phone, ask a Connect administrator to enroll it. Show
them the model and MAC printed on the device. After setup, check the
extension on the screen and dial the echo code to test audio. Report
a lost phone promptly so the administrator can replace its SIP password.

If a phone has just been assigned to you, wait for the administrator to
publish the change. Refresh Odoo once the PBX confirms the new owner.
The web phone and click-to-call become available after confirmation.

If you see **Awaiting PBX confirmation**, your call may already be ringing.
Wait for the call history to update before dialing again to avoid calling
the same person twice.

After a transfer, receiving the call does not give you access to a
separate recording of the previous employee's conversation. If an
administrator moves a number, wait for confirmation before using it.
Your recording may take a moment to appear while Odoo links the audio
to the completed call. If you transfer a call and disconnect, only the
employee who answers can play the new leg as an operator.
Open the recording itself to see its transcript and summary. Separate
conversations from a transfer do not share these results.
If the PBX lost track of the participants during the call, ask your
administrator to review the recording.

These are the default codes. Ask your administrator for any local changes.
Reload your web phone after a new set of codes goes live.

- Dial **\*43** to check your microphone and speaker. Hang up to exit the echo test.
- Dial **\*8** to pick up a ringing phone in your pickup group. Your
  answer stays with the original call even if the group pickup code
  changes before the PBX delivers the call history.
- Dial **##** and a number for a blind transfer. Use **\*7** and the
  number to consult first. End the number with **#** or wait for the
  dial timeout. Hang up to finish or press **\*\*** to cancel.
- Transfer a call to **7000** to park it. Dial its slot (7001–7020) to retrieve it.
- Enter a conference number and its PIN if required.
- In a voice menu, enter the announced digits or a listed employee
  extension if enabled. Press **#** to finish a short choice that also
  starts a longer number. Listen for another prompt after invalid input.

A listed number can also play an announcement or connect you to a
different extension. Stay on the line during a short pause or hold music.

![Reception sends busy calls to the support queue and other missed calls to voicemail](images/forwarding.png)

Open **My Forwarding** to select destinations for busy, unavailable and
unanswered calls. A blank choice uses the administrator's default. Saved
changes take effect after the administrator publishes the configuration.
If you see **Try my approved mobile after my phones**, you can turn it on
for direct calls. If the mobile also goes unanswered your usual internal
forward applies. Ask a Connect administrator to change the mobile number.

Under **Queue Availability**, choose **Available**, **Break** or **Sign out**
for each assigned queue. Wait for the phone status to reflect the change.
Break and sign-out pause new queue offers. They keep your current call.

Under **Queue Callbacks**, you see your assigned pending requests. Check
the last request time and the number of missed calls. **Call** rings your
phone first. Answer to dial the caller. Wait a minute before retrying.
Choose **Complete** when finished or **Cancel** when no callback is needed.
Remove the Pending filter to see resolved requests.

Open **Voicemail** to download your messages. A message can arrive after
the call appears in the journal. **Connect → Calls** shows the call and
any conversation recording. The channel details show the route and queue
waiting time for calls handled by Oduist PBX. When you leave a consultation
and the other two people continue talking, the call stays active until
they disconnect. The first channel shows the time of the transfer.

If your team uses supervision, a supervisor can call in to listen or
give you one-way coaching on announced customer calls. The customer
does not hear the coaching. On incoming routes with a satisfaction
survey, ask the caller to stay on the line and hang up first. The PBX
plays the question and collects one rating from 1 to 5.

Your administrator can select which employee and provider calls are
recorded. The call stays in your history when recording is disabled.
A queue recording follows the person who answered.

If your administrator archives audio, use the same recording player.
Only recordings you are allowed to open are available. An expired
recording can still have a transcript and a summary.
