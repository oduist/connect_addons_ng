# ElevenLabs API catalog

Open **ElevenLabs → Configuration → API catalog** as a Connect administrator. Search a title, operation name or API path. Filter by area and access.

- **Run here** opens a typed form. Select a request format when there are alternatives. Optional empty inputs are omitted. **Send null** explicitly sends a null value and may clear a setting. Use **Insert JSON example** for objects and lists. Replace sample values with real IDs and check the [provider reference](https://elevenlabs.io/docs/api-reference/introduction) for nested settings.
- **Odoo form** opens the owning workflow, for example agent publication, verified campaign scheduling or document removal. These workflows check additional business rules.
- **Server only** explains why an operation has no direct form. Examples include credentials issued for streaming clients and actions that affect all campaigns.

Use **Run request** for reads. For changes, sensitive reads and billable operations, select **Review request**, verify the inputs, then **Confirm and run**. Approval lasts five minutes and covers only these parameters, user and company. Changing inputs requires another review. The provider can impose additional permissions and subscription limits.

## Common tasks

- List secrets, environments and variables. Secret values are masked. Record the returned resource ID and use references in your agent configuration.
- Inspect tool executions, MCP servers, per-tool approvals and configuration overrides. MCP requires workspace access. Keep individual approvals enabled. Configure procedures on the intended agent branch, then save an agent draft to compile them.
- Query costs, evaluation criteria, test invocations, issues, topics and deployment history. Review merge proposals here. Use the agent version actions to release changes.
- For speech, choose synthesis, dialogue, voice conversion, isolation, forced alignment or a voice library operation. Supply the audio and transcript for alignment. Confirm voice and sample rights where requested. The provider may require separate voice verification.
- Use **Next page** for results with a cursor, page number or continuation ID. Listen to voice design samples beside their generated IDs. Audio and archive responses can be downloaded. Streaming REST responses in this screen are collected up to 32 MiB. Use the server client for longer streams.
- Use **Clear** to remove the current inputs and results. Exports and downloaded files are outside Odoo retention controls. Protect or delete local copies after use.

## Recovery

An empty HTTP 204 is a successful deletion. Some operations also accept
HTTP 200. Check the resource before trying again. For response tests,
ElevenLabs can archive a deleted test. A subsequent HTTP 404 confirms
that the test is unavailable, without proving permanent erasure.

If **Get Outbound Campaign Configuration** returns HTTP 404, check the outbound campaign
settings and your access to the selected workspace in ElevenLabs. A workspace
can list campaigns even when it has no outbound configuration. This lookup
does not create defaults or change routing.

Do not repeat a change after a timeout. Check **Configuration → Delivery log** and reconcile the provider's state. The same request is blocked while its outcome is unknown. Use **Close after review** only once you know the result. The log stores request metadata and a keyed digest, without the body. Resolved entries expire after seven days. Pending and uncertain API requests remain until resolved. Deletion requires a creation receipt from this database. An imported resource remains under its original owner's control.
