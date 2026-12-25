# connect_infobip

[Design and contracts](../specs/connect_infobip.md)

Route webhook events to Calls API actions. Preserve dialog correlation, platform timeouts
and recording attachments. Check the shared-token validator for both Basic password and
token forms.

Exercise retries and delayed status events, plus per-user WebRTC and SMS or WhatsApp
dispatch with another provider installed.
