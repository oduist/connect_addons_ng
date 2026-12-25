# connect_memory

[Design and contracts](../specs/connect_memory.md)

Preserve the outbox/inbox pull contract. Capture failures must leave the originating
business operation intact. Keep external engine API calls in the gateway.

Exercise retries, backfill, duplicate delivery and inbox access. Check the [gateway
setup](deploy/SETUP.md) before changing the service contract.

Upgrade-only package. Maintain the implementation in [connect_hindsight](../connect_hindsight/AGENTS.md). Keep the existing 15.0 model names and external IDs.
