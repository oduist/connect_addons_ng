# Video Meetings

When the LiveKit integration is installed, meetings hosted from Odoo run
right in the browser, and people without an Odoo account can join too.

## Join a meeting

You join a meeting through its link — there is nothing to install:

1. Open the meeting link you received (or click **Join Meeting** on the
   room form if you have access to it).
2. Type a display name if asked; no account or password is needed for
   guests.
3. Grant the browser access to your microphone and camera when asked.

## In the meeting

- Use the on-screen buttons to **mute**, turn the **camera off/on**, and
  **leave**. If your browser has no camera or you refuse access, you still
  join, and the buttons show which devices are on.

## Meeting links

Each room has a **Public URL**. Anyone with the link — colleagues or
external participants — can open it and join. The link is unique and
unguessable, so treat it like the meeting key.

## Setting up a meeting (administrators)

Creating rooms is an administrator task. A Connect admin goes to
**Connect > LiveKit > Rooms** and creates a room (or uses the **New
LiveKit Meeting** action on a contact), gives it a subject and, if a
recording is wanted, ticks **Record Meeting**. The admin then shares the
room's **Public URL** with the participants.

## Recordings

If **Record Meeting** was enabled, the recording appears under **Connect >
Recordings** after the room closes, by default 5 minutes after the last
participant leaves. The recording can end with this silence. An organizer with
access to the room form can use **Close Room** to finish at once. The recording
contains audio only. When
transcription is turned on for your workspace, the recording is transcribed
and summarized automatically.

An organizer with access to the room form can click **Stop Recording**.
The recording stays off when another guest joins. Click **Start Recording**
to resume in a new recording.

## Web phone calls

When your administrator enables the LiveKit web phone, open the phone
icon to dial a number. **Cancel** also works while the call is connecting.
A call that you cancel before the other side answers appears as canceled in the
call history. If the phone cannot join the call, it displays a warning and returns to
idle. **In call** appears when the other side answers. If the phone is
open in several browser tabs, answering in one tab stops the ringing in
the others. Clicking a phone number in Odoo during a call ends that call
and dials the new number. Closing the tab ends the call. An incoming call that ends before you answer appears as unanswered
in the call history.

Select **Oduist** in the idle phone header to open the product card.
If **Documentation** is available, select it to hide the phone and
open the Connect guides.

## Notes

- Meetings are audio + video in the browser; nothing to install.
- The organizer can end the meeting for everyone with **Close Room** on the
  room form.
- If you don't see the LiveKit menu, that is expected — meeting
  administration is limited to Connect admins, but meeting links work for
  anyone you share them with.
