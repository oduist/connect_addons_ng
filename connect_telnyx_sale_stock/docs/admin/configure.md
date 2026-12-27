# Choose what inventory information to share

The bridge installs with Telnyx Sales and the Odoo Sales and Inventory
integration. It adds two independent options to the assistant's
**Sales** tab for Connect administrators.

- For **Answer price questions**, choose a **Public availability warehouse**
  in the same sales company. Leave it empty to share prices alone.
  Select tracked public variants and test an item with reservations.
  Only the availability of one sales unit is returned. The caller cannot
  change warehouses or request an exact quantity.
- For **Offer order status**, enable **Include delivery progress** if the
  buyer may approve a spoken delivery update. The portal mentions both
  statuses. Changing this setting after a customer approves can prevent
  the assistant reading the previous approval. Start a new call to retry.

Save and push the assistant if automatic synchronization is disabled.
Before creating test shipments, turn off delivery SMS and email in
Inventory in the test company. Completing a transfer can trigger those
standard Odoo notifications independently of Telnyx.
Verify a pending, partially shipped and fully shipped order in a test
company. On a partial shipment, cancel the remaining backorder and check
that the buyer still hears a partial delivery. Cancel every transfer on another order and verify that the
assistant reports cancellation only with delivery consent. Test an order
without transfers separately. Its reply omits delivery progress.
Odoo 18 and some Odoo 19 builds leave the delivery field empty in both
cases. With delivery consent, the assistant checks the linked transfers
to distinguish a cancellation from an order awaiting its first transfer.

For two-step delivery, complete the internal pick and cancel the outgoing
shipment. With zero units delivered, verify that the assistant gives only
the order status even if Sales marks delivery complete.

Odoo sends no warehouse
name, location, stock count, tracking reference, package detail or
address to the assistant. It neither reserves inventory nor validates
a transfer.

## Changing delivery visibility

Temporarily disabling delivery details leaves the original withdrawal option available on the order. The customer can revoke before sharing is enabled again.
