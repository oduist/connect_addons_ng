# connect_elevenlabs_twilio

[Design and contracts](../specs/connect_elevenlabs.md)

This auto-installed bridge owns TwiML routing to agents, transfers, the published directory
and call-flow speech. Keep Twilio imports and PBX references out of the parent AI module.

Check installation with both parents, inbound number and extension routing, and fallback
when an agent is unavailable. Run both bridge and routing suites.
