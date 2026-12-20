# Publish prices for phone calls

The Telnyx Sales bridge installs automatically with Telnyx and Sales.
All sales tools start off. Only Connect administrators can configure them.

1. Choose a dedicated incoming route with an explicit company and verify
   the Telnyx binding and webhook signatures.
2. Open **Telnyx → AI Assistants** and select an assistant. On **Sales**,
   select the same **Sales company** and turn on **Answer price questions**.
3. Pick up to 200 **Public variants**. Approval makes the translated product
   name, variant options, reference, sales unit, list price and currency
   suitable for a public call. Check every supported language. Never select
   items with private names or internal codes that must remain secret.
4. Save and push the assistant to Telnyx if automatic synchronization is off.
   Call the number and ask for one reference. Change the price and ask again.

Use a unique reference of 1–40 characters starting with an ASCII letter
or digit. Dots, hyphens, underscores and slashes are allowed after the
first character. Matching ignores case. Odoo checks the approved variants
again for each lookup. An ambiguous reference, an archived variant or a
different company can prevent answers. Correct the list before retesting.

The product's currency applies even for a shared item. Customer pricelists,
order details and cost prices stay private. The assistant uses its initial
language or the language of a uniquely matched contact when configured.
Protected calls and calls answered by staff are excluded.
