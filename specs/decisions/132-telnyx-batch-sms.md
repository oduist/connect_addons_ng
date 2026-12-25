# ADR-132 — Telnyx batch SMS through the Odoo queue

Mass mode clears the single recipient field. Reading it cannot send a
batch and a synchronous loop would bypass queueing and duplicate checks.

Keep Odoo's SMS wizard, queue, worker and per-recipient status handling.
Store the sending company, profile, sender choice and source document
in the restricted sms.sms.telnyx_route field. Split only marked messages
into a Telnyx transport. At dispatch restore the creator's permissions
and recheck the route and consent. Odoo owns the optional document note.
The Connect ledger holds the provider receipt. Private profiles require
individual sends because the standard queue persists recipient and text.
