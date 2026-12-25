# connect_bird

[Design and contracts](../specs/connect_bird.md)

Check the signed envelope before dispatching events at `/bird/webhook`. Keep regional API
requests and template handling in this provider.

Test both legs of callback origination and duplicate events. Cover delayed recording fetches
and message status polling without creating a second ledger row.
