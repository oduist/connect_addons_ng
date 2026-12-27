# ADR-066 — Reusable Telnyx audio

## Context

A greeting can be used in several menus or waiting sequences. Repeating
synthesis at call time changes the prompt when a voice changes and makes
each call depend on the speech API. Telnyx Play needs a fetchable URL,
whereas an authenticated Odoo audio preview must respect model access.

## Decision

Store validated WAV uploads and explicitly generated speech as attachments
on connect.telnyx.sound. Synthesis is an administrator action with a charge
warning. It is never initiated by playing a file or receiving a call.
Ordered playlist lines reference sounds, allowing repeats and a different
order in each playlist. Connect User may read and play sounds and playlists
including their lines. Connect Admin manages them. Referenced items are
protected from deletion.

Use Odoo web content for logged-in previews. Sign a separate short-lived
Telnyx media URL with the database secret, the sound ID, content digest and
expiration. Validate before returning bytes. Replacing audio invalidates
old links. This endpoint serves only library audio, never arbitrary
attachments or recordings. Avoid logging the signature in Connect debug.

A flow may play a playlist before its prompt and substitute a saved sound
for spoken prompt text. A failed fetch continues routing. The web phone
SDK hold operation does not accept a custom playlist and remains separate.
