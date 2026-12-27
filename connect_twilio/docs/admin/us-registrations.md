# US messaging registrations

Open **Connect → Twilio → Messages → US messaging registrations** with
Connect Admin access. Use the US1 account that owns the application.
Check eligibility, current fees, authority to act and applicable onboarding
instructions with Twilio before submitting. Account permissions, carrier
decisions and compliance obligations are separate from Connect access.

## Check a registration

1. Select a list or status operation. Enter the matching SID for an
   individual registration. Check the linked service for a campaign.
2. Select **Check and review** to fetch current information. An empty
   result, an error and a pending review have different meanings. Check
   the rejection code and reason before correcting an application.
3. When investigating a rejected Toll-Free verification, check whether
   editing is allowed and whether the correction window is still open.

![Campaign status lookup with Messaging Service and Twilio campaign SID fields](../images/us-campaign-status.png)

*Select the service and enter the campaign SID. You can check the status with submissions disabled.*

## Prepare a submission

Administrators share one draft per Odoo database. Use **Clear draft**
between applications. Provide only authorized business data. A vetting
token is a secret. It is masked on the form and stored with the draft
until cleared. Changing the operation clears the saved token and fee
review. Use public HTTPS links without credentials, query strings
or fragments for policies and signup evidence.

- For a [brand](https://www.twilio.com/docs/messaging/api/brand-registration-resource),
  first obtain the two profile bundle SIDs from the Twilio onboarding
  process. Select Standard or Sole proprietor. Mock registration still
  creates a resource. Request an SMS code only with authorization from
  the mobile contact. Never enter their code here. Use the separate
  [vetting workflow](https://www.twilio.com/docs/messaging/api/brand-vetting-resource)
  when required.
- For a [US A2P campaign](https://www.twilio.com/docs/messaging/api/usapptoperson-resource),
  select an approved brand and the linked Messaging Service. Check
  available use cases, then enter the eligible code, opt-in flow,
  declarations and examples. Use a separate line for each sample or
  keyword. For [external campaigns](https://www.twilio.com/docs/messaging/compliance/a2p-10dlc/externally-registered-campaigns-api),
  enter the TCR ID. Select CNP migration only for a provider transfer.
- For [Toll-Free verification](https://www.twilio.com/docs/messaging/api/tollfree-verification-resource),
  link the account number first. Provide business registration details,
  traffic estimates, production examples and proof of consent. For a
  correction, provide the full revised information and a reason.

## Confirm and follow up

Enable submissions only when needed. Enter the fee and impact review or
its approval reference. Review the inputs and select **Check and review**.
Only the reviewing administrator can submit that revision within 15 minutes.
Check that the operation and account match your intent. Submission can
trigger fees or an SMS. Removing a campaign or verification can disrupt
delivery. It does not release the number.

If Twilio rejects the request, the error shows its code and nothing is
submitted. The draft stays in place. Correct it and review it again.

After submission, save the returned identifier and check its status.
The input fields are cleared. If the result is uncertain, investigate
directly in Twilio. **Mark as reviewed** clears the submission hold and
disables submissions. Clearing a draft alone cannot lift this hold.
Registration does not create consent or assign a messaging route.
