# ElevenLabs Sales

An agent can describe published variants, prepare a quotation and look up
orders for the customer on the current call. A quotation remains in draft
until a salesperson confirms it in Odoo.

Install **Oduist Connect ElevenLabs Sale** with `connect_elevenlabs`, `sale_management`
and `website_sale`. Enable ElevenLabs, test the connection and set the
public Connect API address to HTTPS. Publish the products the agent should
offer. Twilio is optional. With the Twilio bridge, an agent can also report a
salesperson's published extension.

A Connect administrator manages the four [sales tools](tools.md) under
**Connect → ElevenLabs → Tools**. They share the ElevenLabs agent token.
Order access also requires a verified call with a known contact. A customer
cannot identify an order by its number alone.
