# 096. Separate temporary MMS delivery from access to the message

Use the existing single-recipient SMS composer and the message ledger. Only
accept fresh uploads belonging to this user and composer. Do not publish
attachments from other Odoo records. Normalize still images, strip metadata
and limit the complete batch to ten files and five MiB before and after
conversion. PDF files are downloads and may retain their original metadata.

Telnyx must fetch each file over HTTPS. Commit the receipt and files before
submitting one request in a post-commit callback. Public links expire after
15 minutes and authorize one item only. A crash or uncertain reply leaves a
visible unconfirmed receipt. Never schedule an automatic second submission.
Local masking keeps only temporary carrier copies and no employee link.
A cleanup job removes those copies after the fetch window.

Employee downloads check access to the original message and never disclose
carrier URLs. Keep carrier files out of chatter and link the protected
message instead. On a signed incoming MMS for the configured profile,
stage only validated Telnyx hosts and bounded metadata in restricted fields.
Use a background job to retrieve and validate each complete batch. Never
follow a redirect or forward a credential to an alternate host. Reject
incomplete batches. A masked receipt must never stage incoming files.

The existing assistant photo consent and request-code route takes precedence.
See [Telnyx MMS](https://developers.telnyx.com/docs/messaging/messages/mms-transcoding)
and [incoming media](https://developers.telnyx.com/docs/messaging/messages/receive-message).
