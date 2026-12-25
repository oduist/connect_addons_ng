# ElevenLabs Helpdesk

An agent can create a ticket during a call, look up the caller's requests,
change a ticket and add an internal note. A new ticket links to the current
Connect call.

Install `connect_elevenlabs_helpdesk` with `connect_elevenlabs` and
`connect_helpdesk`. The latter requires **Odoo Enterprise Helpdesk**.
Set up at least one helpdesk team in each company receiving calls and check
the stages available to each team.

Enable ElevenLabs, test the connection and set the public Connect API
address to HTTPS. A Connect administrator can use the **Helpdesk Support
Agent** template and the five [Helpdesk tools](tools.md) under
**Connect → ElevenLabs**. The template gives the agent a starting prompt.
The tool definitions and delivery settings control access to Odoo.
