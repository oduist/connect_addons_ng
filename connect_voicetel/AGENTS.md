# connect_voicetel

[Design and contracts](../specs/connect_voicetel.md)

Keep VoiceML SDK calls, response building and webhook validation in this namespace. Check
the signed public URL including query parameters and use the configured API key. Keep the
module installable without the Twilio SDK.

Exercise JsSIP registration, shared SIP credentials, SMS routing and recording download.
Keep credential reads restricted to the intended owner.
