# Account rates

Open **Connect → Twilio → Account rates** as a Connect administrator.
The lookup requires a configured US1 account. It is read-only in Twilio.

1. Choose [Voice](https://www.twilio.com/docs/voice/pricing),
   [SMS](https://www.twilio.com/docs/messaging/api/pricing),
   [phone numbers](https://www.twilio.com/docs/phone-numbers/pricing)
   or [Elastic SIP Trunking](https://www.twilio.com/docs/sip-trunking/pricing-trunking-resource).
2. Choose **List supported countries** to check coverage. For **Country
   rates**, enter a two-letter ISO code such as US. Voice and Trunking also
   support **Number rates** with an E.164 destination and optional origin.
   Voice v1 is a compatibility lookup with no origin parameter.
3. Click **Get current rates**. Check the currency, time and unit. Use
   **current** for the account rate and **base** for the listed rate. If the
   API omits a price, Connect displays **unavailable**. Multiple prefix
   rules or mobile networks can apply. Keep the sender type, carrier and
   direction in mind when reading the result.

![Voice country rate lookup with time, currency, direction and pricing unit](../images/country-rates.png)

*These are sample rates. Use Get current rates for the selected account and destination.*

Administrators share this draft. A successful lookup clears entered phone
numbers and shows only their last four digits. Clear unfinished drafts
manually. Changing the account, region or filters clears the result.
A lookup places no orders and makes no calls.

The rate alone does not determine the final charge. Check the call legs or
the price on a delivered message for actual usage. Allow for segmentation,
rounding, carrier fees and other services when comparing with an invoice.
