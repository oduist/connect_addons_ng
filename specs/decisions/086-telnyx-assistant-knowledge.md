# 086. Separate routed company answers from public Telnyx retrieval

One remote assistant can answer lines owned by different Odoo companies.
A provider retrieval tool is attached to the whole assistant. A bucket per
company or language does not enforce per-call isolation. Keep scoped articles
inside Odoo and use the authenticated tool route. Derive the assistant,
company and initial conversation language from the call. Only administrators
see or publish source records. Expired and withdrawn answers must disappear
from new searches immediately. Editing published content requires a fresh
review. A PostgreSQL text index changes in the same transaction. Return
only the best matching approved excerpts to the provider.

Support Telnyx native retrieval separately for existing public, company-
neutral embedded buckets. Require an administrator to explicitly approve
the selected list for every caller and verify bucket membership before
publishing. A single assistant can have only one retrieval tool, so combine
bucket identifiers in that tool. Never create a bucket, upload Odoo files,
start a paid embedding job or delete source data on general Sync.
