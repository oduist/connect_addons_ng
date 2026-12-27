# BYOC carrier routing

Bring Your Own Carrier connects a PSTN carrier to Twilio. Plan the SIP
routes with your carrier before publishing any change. Connect uses a
US1 account and verified webhook credentials. Open **Connect → Twilio →
BYOC carrier routes** as a Connect administrator.

## Inspect or import

Choose **New** and a resource type. **Find resources** reads that directory.
Enter the exact SID and use **Load from Twilio** to replace the local
draft with the current configuration. Import preserves callback URLs,
outbound selection and phone registrations. Only hosts are displayed for
existing callbacks. The SID prefixes are NY for a policy, BY for a trunk,
SD for a termination domain, IL for an IP record and IB for a mapping.

Changes require a reference such as a ticket number. Use **Review change**.
The same administrator can confirm the exact revision within 15 minutes.
Enable **Allow routing changes in Twilio** and **Allow BYOC route changes**
in **Twilio → Configuration → Settings → Routing** for publication. Review one change per
submission. Turn publication off when finished.

## Connect outbound calls

1. Create a [connection policy](https://www.twilio.com/docs/voice/bring-your-own-carrier-byoc/api/connectionpolicy-resource).
   Choose **Add target** and enter the carrier's SIP host, optionally with
   a port and transport. For example, `sip:gateway.example.org:5061;transport=tls`.
   Connect excludes credentials, query headers and the `sips:` scheme.
2. Check [target](https://www.twilio.com/docs/voice/bring-your-own-carrier-byoc/api/connectionpolicytarget-resource)
   priority (0–65535, lower values first), weight (1–65535, larger values
   receive a greater share at the same priority) and enabled state. The
   last enabled target of an assigned policy is protected.
3. Create or update a [trunk](https://www.twilio.com/docs/voice/bring-your-own-carrier-byoc/api/byoctrunk-resource)
   with the policy SID. Confirm additional CNAM charges before enabling
   caller-name lookup. The **Publish Connect callbacks** option sends
   the chosen local TwiML application, configured failover and status URLs
   as POST handlers. Otherwise the existing handlers remain unchanged.
4. To change the outbound carrier, select **Use for outbound calls**, review
   all active targets and confirm. Only this step selects a trunk. The
   selection applies to outgoing external customer numbers through the
   browser/SIP dialplan, click-to-call and conference invitations. The
   [participant BYOC option](https://www.twilio.com/docs/voice/api/conference-participant-resource)
   is Beta. Verify availability before combining it with outbound conferences.
   Calls to internal extensions, the employee's SIP and Client legs and
   WhatsApp remain independent. Choose **Return to default routing** to stop
   using this trunk. Switching the Twilio account or region resets selection.

![BYOC policy with an existing SIP target and a second target under review](../images/byoc-target.png)

*The current target has priority 10. The proposed backup has priority 20, so Twilio tries it later.*

## Receive carrier traffic

Use a dedicated **Termination SIP domain** with the trunk SID. Check the
carrier can supply TLS and SRTP before requiring secure SIP. Do not reuse
an employee registration domain. Configure the carrier's termination traffic
and permitted sources with Twilio before sending calls. A termination domain
can also supply the outgoing SIP From header. Check the existing inbound
trunk shown in the review. Setting the From domain leaves that assignment
unchanged. Confirm your carrier accepts the identity before switching.

[IP records](https://www.twilio.com/docs/voice/bring-your-own-carrier-byoc/api/iprecord-resource)
and [source mappings](https://www.twilio.com/docs/voice/bring-your-own-carrier-byoc/api/sourceipmapping-resource)
require an existing Twilio Interconnect connection on the account. Confirm
the assigned IPv4 range before publication. Link the IP record SID to the
termination domain SID. Changing the address requires a new IP record. A
mapping can change its destination domain.

## Recovery and retirement

If Twilio rejects a change, the error shows its code. The record and the
outbound selection stay as they were. Correct the values and review again.

If the result is unconfirmed, check Twilio and reload the exact resource
before making another change. If Twilio has no such new resource, delete
the local record and start a new draft. For an active trunk you can still review
**Return to default routing** with a change reference during a provider
outage. This stops local BYOC use and preserves any unconfirmed result.
It does not change Twilio or the inbound route. Never guess the SID from a name. The local
Delete command leaves Twilio unchanged. **Delete in Twilio** is available
for Connect-created resources only. Return to default routing, detach
dependencies, remove mappings and targets, and verify customer traffic
before retirement. Remove targets from an imported policy directly in Twilio.
