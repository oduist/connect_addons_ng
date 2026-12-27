# connect_twilio

[Design and contracts](../specs/connect_twilio.md)

Preserve the original public URL and body for webhook verification. Check token, shared key
and mixed modes, including key rotation and failure without credential fallback. Keep PBX
logic and messaging routes here and CRM behavior in its bridge.

For recordings follow the [S3 spec](../specs/connect_twilio_s3.md). Exercise both original
provider recordings and customer-bucket playback through authenticated media routes.
Preserve optional SDK loading.

For phone changes verify registration, inbound and outbound status, recording controls and
teardown. Check retries and out-of-order callback delivery.
