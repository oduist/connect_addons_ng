# connect_3cx

[Design and contracts](../specs/connect_3cx.md)

Keep the CRM template usable without the optional Call Control agent. Preserve the Web
Client dial URL fallback and reconcile ReportCall with agent-created calls without
duplicating history.

Check both API key headers and the enable flags. When changing the deep tier, test
`deploy/agent/tests/` and Odoo's deep-tier suite together. Distinguish mocked validation
from a live 3CX test.
