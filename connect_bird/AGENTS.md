# connect_bird

[Design and contracts](../specs/connect_bird.md)

Check the signed envelope before dispatching events at `/bird/webhook`. Keep regional API
requests and template handling in this provider. On Odoo 15 the `post_load` hook in
`__init__.py` lets plain JSON reach this route. Keep it limited to that path, pass other
requests to the wrapped method and keep the raw body for the signature check.

Test both legs of callback origination and duplicate events. Cover delayed recording fetches
and message status polling without creating a second ledger row.
