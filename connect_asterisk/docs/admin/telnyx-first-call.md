# First call through Telnyx with Oduist PBX

Set up one SIP phone, call a mobile you control and call back to the same
extension. Odoo manages the dialplan. Asterisk registers directly with
Telnyx using a SIP username and password. The PBX image includes the AMI
agent. You can leave the separate `connect_telnyx` integration uninstalled.

The screenshots use Odoo 19, Connect 4.6.3, Connect Asterisk 2.2.0 and
`oduist/pbx:2.2.0-r4`. They show a lab with a simulated SIP carrier.
**Replace both fictional numbers** before you publish.

| What you need | Example | Where you use it |
| --- | --- | --- |
| Employee extension | `101` | SIP phone and incoming destination |
| Voice number assigned to your Telnyx connection (DID) | `+12025550123` | Incoming rule and outgoing caller ID |
| A different phone you can answer | `+12025550198` | Only permitted destination in this test |
| PBX private address | `10.0.0.10` / `pbx.internal` | Agent URL and phone registrar |

Use a fresh database and a dedicated Linux host with Docker Compose.
Have a SIP softphone or desk phone on the PBX network and a Telnyx
account enabled for outbound voice. Live calls can incur charges.

## 1. Install Connect Asterisk

1. Add the directory containing `connect` and `connect_asterisk` to the
   Odoo `addons_path`. Use the release matching your Odoo series.
2. In the Python environment running Odoo, run
   `python3 -m pip install phonenumbers jinja2 httpx openai PyJWT`.
   Restart Odoo.
3. Enable developer mode, open **Apps**, run **Update Apps List** and
   clear the **Apps** filter. Search for **Oduist Connect Asterisk** and
   click **Activate**. Odoo installs **Oduist Connect** as a dependency.
   The screenshot shows the module after activation.
4. In **Settings → Users & Companies → Users**, give the person setting up
   the PBX **Connect → Admin** and the employee **Connect → User**.
   Reload Odoo. The administrator should see **Connect → Asterisk**.

![Odoo Apps with the installed Oduist Connect Asterisk module](images/telnyx/app.png)

## 2. Start the PBX

On the Odoo server, open a private Odoo shell for the target database,
for example `./odoo-bin shell -c /etc/odoo.conf -d YOUR_DB`. Read the
token created during installation and store it in your secret manager.

```python
print(env['connect.settings'].sudo().get_param('asterisk_agent_token'))
```

Keep the token out of URLs, shell history, screenshots and logs. If it is
empty, check the selected database and module installation before continuing.

On the PBX host, reserve SIP port 5060 (UDP and TCP) and RTP ports
10000–10199 (UDP). Restrict signaling and media to the phones and the
[Telnyx network ranges](https://sip.telnyx.com/). Keep AMI 5038 on
loopback and allow only Odoo to reach the agent on TCP 8082. Use a
private network or an HTTPS proxy for the agent.

From the repository root in Bash, replace the example values below.
`ODOO_URL` must select the correct database over HTTPS. Bind the agent
to an address on the PBX host reachable from Odoo. If the PBX sits
behind NAT, also export `PUBLIC_IP` and `LOCAL_NET` together before startup,
for example `203.0.113.10` and `10.0.0.0/24`. Forward the SIP and RTP
ports to the PBX and retain the source restrictions.

```bash
cd connect_asterisk/deploy/pbx
export ODOO_URL=https://odoo.example.com
export HTTP_BIND_HOST=10.0.0.10
read -rsp 'Odoo agent token ' ASTERISK_AGENT_TOKEN
echo
export ASTERISK_AGENT_TOKEN
docker compose pull pbx
docker compose up -d --no-build pbx
docker compose exec pbx asterisk -rx 'core show version'
```

Expect Asterisk 24. Keep this shell open for the checks below. For an
Oduflow deployment, use the [Oduflow service preset](oduist-pbx.md#oduflow-service)
with the same settings instead of starting another container.

## 3. Connect Odoo to the agent

Open **Connect → Asterisk → Configuration → Settings**. On the **Asterisk**
tab enable **Oduist PBX** and **Asterisk Enabled**. Enter the private
**Agent URL**, such as `http://pbx.internal:8082`, and save. This example
assumes Odoo can resolve `pbx.internal` to the private PBX address.

Click **PING AGENT**, then **CHECK ASTERISK**. Continue when the agent
shows **UP — AMI connected** and Asterisk shows **UP**.

![Odoo shows the private agent URL, managed mode and both status checks](images/telnyx/settings.png)

## 4. Give the employee a phone

In **Connect → Users**, open the employee or click **New**. Set **Odoo User**
to the employee and **Click-to-call Provider** to **Asterisk**. Save.
The screenshot shows the user after extension assignment.

![Alex Morgan linked to Asterisk with extension 101](images/telnyx/person.png)

Open **Connect → Asterisk → Oduist PBX → Extensions → New**. Set
**Kind** to **Employee**, enter number `101`, name the extension and
select the Connect user. Save and click **Add phone**.

![Employee extension 101 and the Add phone button](images/telnyx/extension.png)

Give the device a name. Check **Asterisk Channel** `PJSIP/101`,
**Extension Number** `101` and **Asterisk SIP Transport** **UDP**.
Save. Odoo derives SIP user `101` from the channel and generates the password.

![The employee phone with channel PJSIP/101 and a masked password](images/telnyx/phone.png)

In the private Odoo shell, retrieve the generated password for this device.
Send it only to the person configuring the phone. Keep it separate from
the agent token and the Telnyx password.

```python
phone = env['connect.asterisk.endpoint'].sudo().search([('asterisk_channel', '=', 'PJSIP/101')])
phone.ensure_one()
print(phone.asterisk_sip_password)
```

## 5. Prepare Telnyx

1. In the Telnyx Mission Control Portal, open **Voice → SIP Trunking → SIP Connections**.
   Create a [credential-based SIP connection](https://support.telnyx.com/en/articles/8096455-how-to-configure-a-sip-trunk).
   Save its SIP username and password for the provider form in Odoo.
2. On the connection's inbound settings, select **+E.164** for the called
   number (DNIS) and caller (ANI). The [number format](https://support.telnyx.com/en/articles/1130706-sip-connection-number-formats)
   matters because the incoming rule matches the leading `+` too.
3. In **Numbers → My Numbers**, assign your voice DID to that connection.
   Use a dedicated test DID because reassignment redirects incoming calls.
4. Associate the same connection with an [Outbound Voice Profile](https://support.telnyx.com/en/articles/4320411-more-about-outbound-voice-profiles).
   Allow the destination country, check the spending limit and confirm
   the DID meets [Telnyx caller ID requirements](https://support.telnyx.com/en/articles/3546251-caller-id-number-policy).

## 6. Add the SIP provider

In **Connect → Asterisk → Oduist PBX → Providers → New**, name the
provider **Telnyx**. Enter `sip.telnyx.com`, **UDP** and port `5060`.
Enable **Register with provider** and enter the connection's SIP login
and password. **Clear Use login in SIP From** so the route can present
your outbound caller ID. The login in the screenshot is fictitious.

Use **RTP**, codecs `ulaw,alaw`, **RFC 4733** and the default Request URI
for the incoming DID. Save. This pilot uses unencrypted SIP and audio.
See [SIP profiles](sip-profiles.md) for TLS and SRTP.

![Telnyx registration enabled and Use login in SIP From cleared](images/telnyx/provider.png)

## 7. Route the DID to extension 101

In **Connect → Asterisk → Numbers → New**, enter your Telnyx DID including
the country code and `+`. Add a friendly name and save. The route below
selects who answers.

![Asterisk Numbers with the example Telnyx office DID](images/telnyx/number.png)

Open **Connect → Asterisk → Oduist PBX → Call Routes → New**. Name the
rule **Telnyx to reception**, select **Incoming**, provider **Telnyx**,
your saved **DID** and destination **101 · Alex Morgan**. Save. A blank
DID would match every number delivered by this provider.

![Incoming rule for the office DID with extension 101 as its destination](images/telnyx/incoming.png)

## 8. Allow one outbound test number

In **Call Routes → New**, name the rule **First test call**, select
**Outgoing** and choose **Telnyx**. Set these fields and save.

| Field | Example | How to adapt it |
| --- | --- | --- |
| Prefix | `+12025550198` | Enter the entire number of the phone you will answer. |
| Number of digits | `11` | Count all digits including the country code. Exclude the plus sign. |
| Strip characters | `0` | Keep the dialed number intact. |
| Prepend | Empty | Send the number as dialed. |
| Outgoing caller ID | `+12025550123` | Use your authorized Telnyx DID. |

![Outgoing rule restricted to the complete test number and its digit count](images/telnyx/outgoing.png)

A full prefix and matching length restrict this rule to one number.
Check existing rules too. The first matching route wins, and another
rule could still allow other destinations.

## 9. Publish and trace both routes

Open **Connect → Asterisk → Oduist PBX → Status and Publication** and
select the **Oduist PBX** tab. Click **Check and preview**. On a fresh
system expect one extension and two routes. Review all pending changes.
When the PBX is idle, click **Apply configuration**. Refresh until
**Active revision** matches the published revision.

![Applied revision 1 with one extension and two routes](images/telnyx/publish.png)

Open **Oduist PBX → Routing Map**. Select the **Applied** revision.
Use **Trace route** to run each check without placing a call.

- **Incoming** with provider **Telnyx** and your DID in **DID after rewriting** should end at `101`.
- **From a phone** with your full test number should show **Telnyx** and the unchanged number.
- Change the last digit and trace again. On a fresh system this number should have no route.

![Routing Map tracing the Telnyx DID to the employee on 101](images/telnyx/map.png)

## 10. Register the phone and check audio

On the SIP phone, add an account. Set the server or registrar to the
PBX address reachable from the phone, for example `10.0.0.10`. Use
port `5060`, transport **UDP**, username and authentication ID `101`,
and the device password from step 4. Enable registration.

Open **Oduist PBX → Diagnostics → PBX Health**. Wait for a fresh report.
Both the device and the provider should show **Registered**.

![PBX Health shows device 101 and the SIP provider registered](images/telnyx/health.png)

You can also check from the PBX shell.

```bash
docker compose exec pbx asterisk -rx 'pjsip show registrations'
docker compose exec pbx asterisk -rx 'pjsip show contacts'
```

Dial `*43` from the SIP phone. Speak, listen for your own voice and
hang up. Fix any local audio problem before calling through Telnyx.

## 11. Make the first call and call back

1. On phone `101`, dial the full test destination from step 8 including
   the `+`. Answer on the mobile and verify the displayed caller ID is
   your Telnyx DID. Speak in both directions and hang up.
2. From the mobile, call the Telnyx DID. Answer on `101`, check the
   caller's number and audio in both directions, then hang up.
3. Open **Connect → Calls → Calls**. Find the two completed calls.
   Check direction, caller, called number and talk time. Compare the
   times and numbers with the call records in your Telnyx account.

![Lab call history with a completed outgoing call and the incoming return call](images/telnyx/calls.png)

The screenshot shows the two lab calls. A completed entry confirms the
PBX recorded an answer. Verify audio on both phones during the live test.

## If a check fails

| Symptom | First check |
| --- | --- |
| Agent unreachable | Check DNS and TCP 8082 from Odoo, the bind address, database selection and the generated token. |
| Telnyx registration fails | Check the SIP connection credentials, host, transport and outbound connectivity. |
| Phone fails to register | Check the PBX address, device password, published revision and any [SIP firewall](sip-firewall.md) block. |
| No outbound route | Trace the digits the phone actually sends. Check for a missing plus, an added `00` or the wrong digit count. |
| Carrier rejects the call | Check the outbound profile, permitted destination, caller ID and **Use login in SIP From**. |
| Incoming call misses 101 | Check the DID assignment, DNIS format and the incoming route on the applied revision. |
| Connected with one-way audio | Check the advertised public address, local network and UDP media forwarding on both sides. |

See [PBX diagnostics](diagnostics.md) for the registration history and call
details. After testing, remove any temporary routes you no longer need,
preview and apply the changes, then trace again to verify the result.
