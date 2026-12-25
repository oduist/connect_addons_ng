# connect_twilio_crm

[Design and contracts](../specs/connect_twilio.md)

Keep the CRM destination optional. Check ambiguous contacts and competing open leads before
routing an inbound message. Reset incompatible defaults on a destination change and preserve
the partner fallback on removal. Run the routing suite with both parents installed.
