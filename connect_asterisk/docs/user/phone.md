# Calling with Asterisk

Select a phone number on an Odoo form to call it. If Asterisk is your
click-to-call provider and your browser phone is enabled, the call starts
in the browser. Otherwise your selected provider handles the call. For
Asterisk desk phones, answer your own phone first to connect to the number.

Open the phone icon in the top bar. The header shows your SIP login after
registration. Drag the header to move the phone, or use the minus button
to hide it without ending a call. While the phone is hidden during a call,
select the red button below the phone icon to hang up.

On Oduist PBX, dial `*43` to test audio. Speak into your microphone and
listen for the echo. If the call takes a long time to connect, tell your
administrator which network you are using.

The green dot shows that the phone is registered. The echo code works
even when no contact matches it. Select **Call** to begin the test.

![A registered browser phone with the echo code *43 and the green Call button](images/web-phone.png)

In **Connect → Calls**, an outbound call started by Oduist PBX through a
Local channel appears as one call. Open it to see the outbound caller ID,
destination and recording when recording is enabled.

When the phone is idle, select **Oduist** in its header to open the
product card. If you have access to **Documentation**, select it there
to hide the phone and open the guides.

- **Keypad** lets you dial with the buttons or type a number and press
  **Enter**. Search by name, phone number or extension and select a match
  to call. Select a customer's avatar to open their record.
- **Recent** groups calls by day. Search by name or number, select a row
  to call back, or select the avatar to open the call record.
- **Favourites** gives you quick access to numbers starred in **Recent**.
  Select a tile to call or use its trash button to remove the shortcut.

Use **Answer** or **Decline** for incoming calls. Declining reports you as
busy, as does a second call during a conversation. The ringer button silences
ringing. During a conversation, **Mute** switches off your microphone.

Open **Keypad** during a call to send DTMF tones, or use **Forward** to
find a person. Press **Enter** to choose a single match. When several
people match, select the desired number. **Back to the call** returns to
the call controls without hanging up.
