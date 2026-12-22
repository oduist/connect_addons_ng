# Connect an ElevenLabs workspace

Open **Connect → ElevenLabs → Configuration → Settings** as a Connect
administrator. Enable ElevenLabs, paste a restricted API key and save. Use
**Test connection** to check workspace identity, plan, usage, environments,
MCP availability and selected read permissions. A replacement key must
identify the same workspace.

**Import all** reads models, voices, dictionaries, tools, documents and
active agents. To select agents, enter comma-separated remote IDs. Use
individual imports if your key is restricted. Refresh voices and models
before editing agents. Refreshing a catalog retains earlier references.
Only completed, nonempty lists mark missing models or voices unavailable.

Import skips local drafts and older linked agents without a comparison
baseline. Open an agent and use **Load remote** to establish one. Make a
local copy first if you need to keep unpublished edits.

Configure [delivery](webhooks-security.md) separately. Import does not
publish tools, change tokens, create numbers or replace workspace settings.
