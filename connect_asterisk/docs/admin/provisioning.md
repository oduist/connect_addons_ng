# Desk phone provisioning

A Connect administrator can enroll one Yealink SIP-T46S, SIP-T46U,
SIP-T53W or SIP-T54W at a time per SIP account. The phone contacts
Odoo from its own network. Discovery works across NAT and requires no
LAN scan. Allow up to 15 minutes for both provisioning runs. This
procedure **sets account 1** on the phone. Check that you can replace it.

## Prepare

1. Publish the employee's SIP phone in Oduist PBX and wait for the
   active revision to match. Use a separate account per device. Choose
   UDP, TCP or TLS. For encrypted media choose TLS with SDES.
2. Set Odoo's web base URL to the HTTPS origin reachable from the
   phone. Use a certificate the phone trusts and keep certificate
   verification enabled. Set the phone's clock correctly.
3. Forward the Authorization and User-Agent headers on
   `/connect/asterisk/provision/`. Preserve the HTTPS scheme through a
   trusted proxy. Disable caching and never log Authorization headers
   or response bodies. Use the phone's standard Yealink User-Agent
   and [common and MAC-specific CFG files](https://support.yealink.com/docs/sip-t53w/manage-configuration-files/0c40799993a44a8788afa29b7bf99588).
   With a trusted TLS proxy, enable Odoo proxy mode and restrict direct
   access to the Odoo port. Verify the device URL without credentials.
   HTTPS should return 401 with a Basic challenge. HTTP must never
   serve a configuration.

## Enroll

1. Open **Connect → Asterisk → Oduist PBX → Desk Phone Provisioning**.
   Click **New**, label the device and click **Start discovery**.
2. On the phone's **Auto Provision** page, enter **Server URL**,
   **Username** and **Password** in separate fields. Keep these
   credentials private. Closing the Odoo dialog hides the password
   permanently. Run provisioning once. No account is delivered yet.
3. In Odoo click **Refresh**. Check the detected model and enter the
   MAC printed on the device. Never approve a request based only on
   the reported MAC. Select the employee's **SIP phone** and enter
   the **SIP server** hostname or IPv4 address reachable from the phone.
   Use the certificate hostname for TLS. The ports are 5061 for TLS
   and 5060 for UDP or TCP.
4. Click **Approve phone**. Run provisioning again on the device.
   Only the matching device file can retrieve the account, once.
   Refresh Odoo. **Delivered** confirms that Odoo sent the file.
5. Clear the temporary login on the phone. Check registration under
   **PBX Health**, then test audio using the configured echo code.

![Reception phone enrollment with the MAC address, SIP phone and server](images/pbx/enrollment.png)

## Recovery

Use **Revoke** before delivery if the login was lost, disclosed or
assigned incorrectly. If discovery expires, the transfer fails, or the
PBX publishes a new revision, start a new enrollment. A disconnected
PBX or a change to the selected SIP phone blocks delivery.

After delivery, revoking the temporary login cannot disable a SIP
account already copied to the phone. For a lost device regenerate
the SIP password and publish the configuration. Check registration
and remove the old device's access on your network.
