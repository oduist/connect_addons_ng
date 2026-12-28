# Manage knowledge

## Import and upload

Use **Settings → Import → Knowledge** to read documents and their folders.
Local descriptions survive another import. Create a folder or source, save
the draft and select **Upload**. Upload a parent folder before its children.
Choose a linked folder and **Apply folder** to move an existing managed item.
A copy starts as a new draft without the original remote identifier.

Only upload content you are authorized to share. For a public URL, choose
automatic sync and a refresh interval if needed. Use **Refresh source**
for one update or **Website crawl** for related pages. Limit both the
number of pages and depth. Check progress before starting another job.
After completion, import Knowledge again to discover the new documents.
If the outcome of a crawl is unknown, select **Start crawl** again. Odoo
follows a job that is still running for the same address and starts no
second one. For any other unknown outcome, check ElevenLabs before sending
another request.

## Retrieve and review

Add documents to the agent's Knowledge Base tab and choose **Enable
retrieval** in its LLM settings. Review and publish. Build or check the
document index using the matching embedding model. When indexing finishes,
enter a question in the agent's Knowledge Base tab. Test semantic or keyword
search and inspect the returned chunks and source documents. Indexing and
retrieval may consume credits.

Check dependencies on the document before removal. Unlink it from agents,
publish their changes and check again. Delete only empty managed folders
and managed documents with no remaining links. Deleting the local record
leaves the remote object in place.
