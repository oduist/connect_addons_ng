# Voice dialing permissions

Use **Connect → Twilio → Voice dialing permissions** with a US1 account.
Only Connect administrators can review and change the account. This form
controls [Voice geographic permissions](https://www.twilio.com/docs/voice/api/dialing-permissions-resources).
SMS destination permissions are separate.

## Check destinations

* Choose **Search permissions** to list destinations. Filter by ISO country
  code, continent, international dialing code (such as `+44`) or permission
  class. The result is a directory. A filter cannot authorize a change.
* Choose **Review countries** and enter the returned two-letter country
  codes. Use one code to see [special service prefixes](https://www.twilio.com/docs/voice/api/dialingpermissions-highriskspecialprefix-resource).
  They describe the special service class. Other ranges may be restricted
  for toll fraud. A calling code can cover more than one country.
* Use **Subaccount inheritance** to inspect whether the subaccount uses its
  parent policy. Change [inheritance](https://www.twilio.com/docs/voice/api/dialingpermissions-settings-resource)
  separately. Verify the parent policy before enabling it. Check the effective
  permissions after switching to independent settings.

![Voice dialing permission review for GB with separate low-risk, special service and toll fraud settings](../images/dialing-permissions.png)

*Compare the current and proposed policy for each class. Leave unrelated classes on Keep current value.*

## Review a change

1. Enable **Allow Voice permission changes**. It starts off. Record the
   approval reference and list exactly the countries to change.
2. Choose **Allow** or **Block** for specific classes. Leave all other
   classes on **Keep current value**. High-risk special services can include
   premium destinations. Opening toll fraud ranges may expose the account
   to expensive calls. Review all affected applications and explicitly
   acknowledge high-risk openings or changes to inheritance.
3. **Check permissions** shows current and proposed policy for each changed
   destination. The same administrator can apply it within 15 minutes.
   Twilio must still return the same policy and, for one country, the same
   special prefixes. The scope includes other applications on the account.
4. **Apply reviewed changes** sends one [bulk update](https://www.twilio.com/docs/voice/api/dialingpermissions-bulkcountryupdate-resource)
   or one inheritance change. Connect checks the effective values after
   submission. If the result is uncertain, use **Recheck submitted settings**.
   This performs a read only. Reconcile any difference with Twilio before
   another review or switching accounts. A switch clears the local review.
   If Twilio rejects the change, Connect shows the error code and keeps the
   form for a correction. Nothing needs to be rechecked.

Changes affect outbound calling through Twilio. A local form edit or an
Odoo rollback cannot restore a remote policy. Keep the previous settings
for recovery. Calls remain subject to Twilio and carrier checks.
