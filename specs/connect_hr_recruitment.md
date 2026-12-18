# Connect Recruitment

An optional, provider-independent extension of `res.partner`. Dependencies
are `connect_hr` and `hr_recruitment`. No new models or access grants. The
`_connect_document_types()` entry `applicants` targets
`hr.applicant.partner_id` for applications for the selected contact.
It pre-fills `default_partner_name` when starting an application, without searching by a private phone number.

See ADR-076 for filters, record rules, bridge entitlement and creation.
The installed application's form enforces all required fields and access
on save.
