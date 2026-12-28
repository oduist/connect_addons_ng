# Sales tools and setup

1. Open **Connect → ElevenLabs → Tools** and choose **Publish tool** for
   each sales tool you intend to use. Check the HTTPS callback URL first.
2. Add the published tools to the agent. Select **Review changes**, complete
   the required tests and choose **Publish**. Review the agent's delivery
   settings so that Odoo supplies the call context at initiation.
3. On a test call, select a product variant and create a draft quotation.
   Check its customer, company, quantity and price in **Sales → Quotations**.
4. After upgrading, changing the public address or rotating the agent token,
   publish the affected tools again. Review agent changes separately.

## Caller verification

The server accepts JSON POST requests under `/connect_elevenlabs_sale/` with
the `x-elevenlabs-agent-token` header. Keep the token out of prompts and URLs.

Order tools require `call_id` and `channel_sid` from the dynamic variables
`sip_connect_call_ref` and `sip_connect_channel_sid`. Odoo checks the agent,
the active call and its company. If supplied, `partner_id` must match the
call's contact. On outgoing and internal calls it may also name the employee
who dialed or the owner of the calling number, since initiation can suggest
them before the customer is known. Orders always belong to the call's
contact. The context ends when the caller hangs up or
after 24 hours. If the status of the caller's own line is unknown, it ends
with the call or after post-call processing. An anonymous caller has no order access. A catalog lookup without
a call uses the public site's company.

## Tool reference

| Tool | Route suffix | Inputs and result |
|---|---|---|
| `get_products` | `get_products` | Omit `category_id` or send 0 for all published saleable variants except combos. A positive public category ID includes its subcategories. |
| `create_sale_order` | `create_order` | Supply a variant `product_id` and a positive `product_quantity` (default 1). The response contains the new draft's `order_name`. |
| `get_sale_order_info` | `get_order` | Supply the exact `order_name` to see the status, items, quantities, delivery date, weight with its unit when available, salesperson and published extension. |
| `get_sale_orders` | `get_orders` | Returns references for the verified customer in the agent's company. |

The catalog includes variant and template IDs, variant name, public
categories, sales description, list price and currency. The stock figure uses
the variant's free quantity when Inventory tracks the product. A null value
means availability is unknown, as for services and untracked goods. A catalog
lookup reserves no stock. Odoo calculates the quotation price from the
customer's pricelist, currency and quantity. The quotation uses the
customer's language and default invoice and delivery addresses. Delivery
dates use the customer's time zone, then the company's, and otherwise UTC.
Order items exclude shipping charges, discounts, down payments and products
with zero quantity, such as optional ones the customer has not chosen.

With **Oduist Connect Sale** installed, a new quotation is linked to the call
unless the call already has an order.

If a creation request times out, check existing quotations before repeating
it. Each successful creation prepares a new quotation.

## Prepare a Reception listing

Connect administrators can open an active saleable product and choose
**Actions → Prepare ElevenLabs Reception listing**. Select a specific
variant if the template has several. Review the name, customer description
and price. Internal notes, cost and Odoo inventory are excluded. The initial
draft keeps the item inactive. Services use quote mode. Use the Reception
product readback to check location stock separately. Sending a price
requires matching company and Reception currencies.
