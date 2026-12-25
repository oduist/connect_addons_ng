# connect_crm_telnyx_product upgrade compatibility

Implement features and tests in [connect_telnyx_crm_product](../connect_telnyx_crm_product/AGENTS.md).
Keep this legacy package installable and non-automatic for upgrades.
Follow [bridge upgrades](../specs/decisions/103-integration-upgrades.md).
Check external IDs, existing data and third-party dependencies on upgrade
before retiring this package. Run the core bridge upgrade suite.
