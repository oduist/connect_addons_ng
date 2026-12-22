# 103. Provider-first names and upgrade-only compatibility packages

Use connect_<provider>_<integration> for provider bridges. Keep the optional
Odoo dependencies at the bridge boundary (ADR-031). A documentation family is
editorial: agents can be products even if they depend on a phone provider.
The shared catalog groups guides after audience checks and preserves published
slugs independently of technical names. The tile measures the parent only.

## Upgrading from app lists

Many installations upgrade through Apps without a pre-base script. Keep the
old manifests installable, non-automatic and dependent on the new packages
and an installed parent. This also reaches them on parent upgrades. A migration
in the old package alone runs too late: the replacement loads first. Its
pre-init hook must adopt existing external IDs and ownership before loading
data. Keep model names and business IDs stable. Never rename an application
over an existing ir.module.module row. Check for collisions before writing.
Installation mode reapplies even noupdate XML. Create the booking reminder
only when missing to preserve the operator's schedule.

Retire an empty package at the end of the upgrade, after all consumers
have loaded. Keep a compatibility package installed while a third party
depends on it. Do not uninstall business records. Keep the old folders for
as long as direct upgrades from pre-transition versions are supported.

## ElevenLabs

The existing document store talks directly to ElevenLabs. Move it into
connect_elevenlabs during a parent upgrade, retaining its models, relation
and attachments. Keep the old package free of Enterprise dependencies in
this release. Adding knowledge would block the upgrade on Community before
any migration could execute. Reuse its name for an optional article publisher
only after the transition, with a preflight for sites skipping this release.
