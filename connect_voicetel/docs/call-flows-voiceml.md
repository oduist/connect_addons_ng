# Call Flows & VoiceML Apps

## Call flows

**Connect ▸ VoiceTel ▸ Call Flows** builds IVR menus and ring groups without
writing markup.

| Section | Fields |
|---------|--------|
| **General** | Name, language and voice for `<Say>`, **Record Calls**, **Gather Input** |
| **Gather Settings** | Input type (DTMF, speech, both), timeout, number of digits, speech hints |
| **Prompt Message** | Spoken before the menu; **Invalid Input Message** when no choice matches |
| **Choices** | Digits (or a spoken phrase, in any letter case) → extension. The longest matching phrase wins. |
| **Ring Users** | Users rung at once; each rings on every device registered with their SIP credential |
| **Voicemail** | Prompt played before recording when nobody answers or no ring user has a SIP account |

Assign an extension with the **Extension** button, or route a number to the
call flow.

Speech recognition and the `voice` names depend on the TTS/STT engines
configured on the VoiceML account.

## VoiceML apps

**Connect ▸ VoiceTel ▸ VoiceML Apps** holds custom voice applications. Each
app is mirrored as an Application on the VoiceML account whose voice URL
points at `/voicetel/webhook/voiceml/<id>`.

| Type | Content |
|------|---------|
| **VoiceML** | Raw markup, rendered as a Jinja2 template with the request parameters (`From`, `To`, `CallSid`, …). Parameter values are XML-escaped. |
| **Python** | A script that builds the markup with the module's VoiceML classes (`VoiceResponse`, `Dial`, `Gather`, …) and assigns it to `self.voiceml`. Saving checks the syntax without running the script. |
| **model.method** | Calls `model.method(request, params)` on an Odoo model. The **SIP Domain Calls** app is one: it routes every call placed from a registered device. |

VoiceML accepts the full Twilio voice verb set except `<Pay>`; `<Dial>`
supports `<Number>`, `<Sip>`, `<Client>`, `<Conference>`, `<Queue>` and
`<Application>`. Only `<Sip>` to the tenant domain reaches registered
devices.

!!! note "The SIP Domain Calls app is required"
    New tenant SIP domains point at it unless another app is selected. An
    app cannot be deleted while a domain uses it.
