# SIP profiles and inbound identity

A Connect Admin can edit SIP options on **Providers** and managed **Endpoints**.
Review the preview and publish the configuration from **Status and Publication**.
The external sidecar leaves the customer's PJSIP configuration alone.

## Signaling and media

- Choose UDP, TCP or TLS. A provider defaults to port 5060, or 5061 when
  selecting TLS in the form. Confirm the remote port with the provider.
  WebRTC devices continue to use DTLS-SRTP and their WebSocket connection.
- Enter an optional outbound proxy **host** and port separately. Leave the
  port at zero for the transport default. The proxy applies to calls,
  qualification and outbound provider registration. Inbound identification
  uses the proxy address unless you specify another **Inbound source**.
- Set codec preference in order, for example `alaw,ulaw,g722`. Also
  available are `gsm` and `opus`. An Opus-only peer may need a separate
  transcoder for announcements, recording or calls to other codecs.
- Use RFC 4733 for DTMF unless your provider specifies another mode.
  **Qualify every** sends SIP OPTIONS at that interval in seconds.
  Zero disables probing.
- **Force rport**, **Symmetric RTP** and **Rewrite Contact** control SIP
  replies, media return addresses and contact routing. Verify registration,
  inbound and outbound calling and two-way audio after any NAT change.

![SIP and media settings for the lab carrier with RFC 4733 and symmetric RTP](images/pbx/sip-media.png)

## Direct SIP TLS

Mount a separate certificate and unencrypted private key below the
existing read-only TLS directory. The PBX user needs read permission.

| File under `PBX_TLS_DIR` | Purpose |
| --- | --- |
| `sip/fullchain.pem` | SIP server certificate followed by its intermediates |
| `sip/privkey.pem` | Matching private key, readable only by the PBX and deployment owner |
| `sip/ca.pem` | Optional trust bundle for upstream TLS. The system CA bundle is the default. |

Restart the service after installing or renewing the files. Confirm
**SIP TLS listener ready** under **Status and Publication**. The managed
agent also reports this before the first publication. Permit TCP 5061 only
from appropriate sources. A WSS certificate at the root of `PBX_TLS_DIR`
does not enable the separate SIP listener. The Oduflow bridge also needs
a port mapping to accept external TLS clients.

TLS uses server certificate verification for outbound connections. Use
the provider hostname matching its certificate. Choose **SRTP (SDES over
TLS)** when supported. TLS alone protects signaling. Check the phone's
media status for SRTP. The transport setting selects outgoing signaling
and the incoming call dialplan checks the secure channel. It does not
disable the shared plain SIP registration sockets. Restrict access to
those sockets independently through [SIP Firewall](sip-firewall.md).

## One inbound address, several accounts

Select one primary provider per source address. Set **Share inbound source
with** on the other accounts. This uses the primary provider for inbound
identification, media settings, DID and caller extraction. Outbound
credentials, proxy and media settings remain separate. Only add providers
that trust the same inbound signaling source. The agent checks for DNS
aliases resolving to overlapping IPv4 addresses during publication.

Put specific DID rules before the shared catch-all. A DID or catch-all can
belong to only one provider within that group. Calls appear under the
primary SIP channel. **PBX Diagnostics** shows the route's logical provider.

## Normalize incoming numbers

![Inbound identity with Request URI for the DID and Asterisk caller ID](images/pbx/inbound-identity.png)

For managed incoming calls, Connect uses the normalized caller and DID
to match contacts, leads and tickets. A trunk presenting the same digits
as an employee extension still counts as an external caller. If no rule
matches, Connect finishes matching when the call ends.

By default, the Request URI supplies the DID and Asterisk supplies the
caller ID. On the primary provider choose **Inbound identity**. For the DID
you can instead select To, P-Called-Party-ID, Diversion, X-Original-To or
a numeric X-DID. For the caller select From, P-Asserted-Identity,
Remote-Party-ID or a numeric X-Caller-ID. Use only headers your provider
populates and validates. Preserve the default caller ID where required to
honor caller privacy.

The SIP user part must contain up to 20 digits with an optional leading
plus. Strip characters first, then prepend. The plus counts as a character.
For example, stripping 2 and prepending `+` changes `0015550101` to
`+15550101`. Use the normalized number on the DID rule. Missing or
malformed explicitly selected headers reject the call. With the default
caller ID, a withheld, non-numeric or already prefixed caller is accepted
without rewriting. A legacy account name in the default Request URI can
still reach a catch-all. A header can only select a configured inbound
destination.
