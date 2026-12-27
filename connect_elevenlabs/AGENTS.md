# connect_elevenlabs

[Design and contracts](../specs/connect_elevenlabs.md)

Keep this module usable without Twilio, Sales and Helpdesk. Test tool authentication
separately from signed post-call events and scope tool actions to the current conversation.

Knowledge storage lives here. Follow the [knowledge
spec](../specs/connect_elevenlabs_knowledge.md) and preserve document and attachment
identities on upgrade. Check the contract suite for tool changes and the Node audio suite
for playback.
