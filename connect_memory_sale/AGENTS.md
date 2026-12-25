# connect_memory_sale

[Design and contracts](../specs/connect_memory_sale.md)

Keep sale, invoice and payment capture in this bridge. Exercise partial reconciliation and
repeated processing without duplicate events. Check the payment digest separately from
individual captures and verify the parent outbox contract.
