# ElevenLabs knowledge documents

The `connect.elevenlabs_knowledge` model checks administrator CRUD permissions before making remote changes. A linked document has immutable content. Copying creates a new upload without links, status or remote identity. Renames propagate errors. Remote deletion tolerates 404 responses and releases the local link. An unconfirmed crawl leaves an already linked document publishable.

`sync_with_elevenlabs` follows distinct cursors until the last page, reads the document type and metadata size, and resolves parent folders in a second pass. It preserves local descriptions and does not upload imported content. File uploads use the raw content of the Odoo 20 binary field. Uploading a document leaves its agent links to the next reviewed publication. Starting a crawl first adopts a queued or running job for the same URL, which covers an earlier request without an answer. Checking a finished crawl releases its identifier, so that the site can be crawled again.
