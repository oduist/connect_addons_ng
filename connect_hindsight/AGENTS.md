# connect_hindsight

[Design and contracts](../specs/connect_hindsight.md)

Preserve the outbox/inbox pull contract. Capture failures must leave the originating
business operation intact. Keep external Hindsight API calls in the gateway.

Exercise retries, backfill, duplicate delivery and inbox access. Check the [gateway
setup](deploy/SETUP.md) before changing the service contract.
