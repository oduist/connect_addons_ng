# connect_telnyx_website

[Design and contracts](../specs/connect_telnyx_website.md)

Route from the current site on the server. Keep guest credentials short-lived and isolated
from employee credentials. A signed website leg alone cannot authorize Sales Desk actions.

Test guest sessions and employee PIN flows independently. Run the website calls suite and
`node --test tests/guest_phone.test.mjs`. Verify editor previews and microphone permission
handling.
