# Upgrade and recovery

When updating an existing database, upgrade `connect_telnyx` before running
core-only tests or a separate Connect upgrade. This installs the default
values for new employees and settings even while Odoo is loading the core
module. Existing phone settings and routing choices are preserved.
Private message receipts stay hidden during a core-only registry rebuild.
Once the full application loads, the usual company and call permissions apply.

## Upgrade an existing Odoo 18 or 19 database

1. Back up the database and filestore together. Rehearse on an isolated
   copy with outgoing requests and scheduled jobs disabled. Keep the
   production webhooks and the deployment identity on the original system.
2. Deploy the matching Connect modules together. Update the Apps list and
   upgrade `connect_telnyx` with `connect` and the installed Connect modules
   that changed, including `connect_book`, `connect_crm` and `connect_twilio`
   where applicable.
3. Check the following modules in Apps. An upgrade from an earlier release
   such as `18.0.1.4.10` or `19.0.1.5.0`
   can leave new integrations uninstalled even when all dependencies
   are present. Install the applicable modules in the order shown.

| Existing apps | Integration to check |
| --- | --- |
| Calendar | `connect_telnyx_calendar` |
| Connect CRM | `connect_telnyx_crm` |
| Connect CRM with Product | `connect_telnyx_crm_product` |
| Sales | `connect_telnyx_sale` |
| Sales with Inventory and `sale_stock` | `connect_telnyx_sale_stock` |

4. Check an existing number, its schedule, a published flow and its draft,
   an employee's devices and a sample of call and message history. Verify
   the employee's view of queues and mailboxes before enabling traffic.
   The upgrade itself requires no account sync.
   [Verify the installation](verify-installation.md) before resuming calls.
5. If validation fails, restore the previous code, database and filestore
   together before resuming calls.

## Account checks and recovery

Open **Telnyx → Settings → Telnyx API**. **Check balance and routes**
reads account balance, available credit, phone numbers, TeXML applications
and messaging profiles. It also checks the webhook verification setting.
Review the last check time and any warnings. **Review and sync account**
shows the individual changes. A check never applies changes.

The warning threshold is in the account currency and compares **available
credit**, which can differ from the account balance. Zero disables early
warnings. Exhausted credit is still reported. Unavailable data is displayed
as unknown. **Monitor account every 30 minutes** is off by default. When
enabled, active Connect administrators receive an in-app notification on a
change of issue type and once on recovery. Offline administrators can
read the last result in Settings. No email is sent.

### Moving or restoring a database

1. Neutralize a test copy before starting workers. Keep outgoing connections
   disabled while restoring. A full machine image including PostgreSQL and
   the Odoo data directory can duplicate every local identity check.
2. Keep the **Connect API URL**, Telnyx API key and account consistent.
   The database name, UUID, PostgreSQL OID and deployment identity all
   participate in the binding. Odoo creates a private marker named
   `.connect-telnyx-instance` in its data directory, outside the filestore.
   When the data directory is read-only, Odoo uses the service account's
   `~/.local/state/odoo/` directory instead. Persist the marker across
   restarts. Multiple machines serving the same database
   need a shared directory or one stable `CONNECT_TELNYX_DEPLOYMENT_ID`
   in every worker environment. Use a distinct value on other installations.
   Restart all workers after changing it.
3. After the first upgrade to this binding, a move or a key change, use
   **Review and sync account**. Verify the account, public address, applications
   and numbers. Choose **Authorize database** to restore the local binding.
   This resets automatic synchronization, monitoring and paid number operations.
   Recheck pending orders against the portal and verify private storage again.
4. Only use **Apply sync** after reviewing the proposed webhook and number
   changes. Shared applications can route calls from other installations.
   Enable automatic updates or monitoring separately if needed.

A neutralized copy cannot be authorized through the review screen. Start
a new authorized installation for live operation. No pending order is
automatically resubmitted after changing deployment identity.

The review checks messaging separately from voice. Numbers with no listed
SMS or MMS capability, an unverified product, or an incomplete messaging
inventory keep their current profile. A change in capability invalidates
the preview. **Create on sync** marks applications without a matching
remote resource. Review these separately from changes to existing webhooks.

## Migrating provider extensions

Keep the compatibility folders on the add-ons path. Upgrade the installed
provider and extensions together. Do not uninstall the original packages.
Update any custom manifests and XML references using this list.

| Previous name | Current name |
| --- | --- |
| `connect_calendar_telnyx` | `connect_telnyx_calendar` |
| `connect_crm_telnyx` | `connect_telnyx_crm` |
| `connect_crm_telnyx_product` | `connect_telnyx_crm_product` |
| `connect_sale_telnyx` | `connect_telnyx_sale` |
| `connect_sale_stock_telnyx` | `connect_telnyx_sale_stock` |

Check that there is one appointment reminder job with its original interval
and active status. Verify a booking and its calendar event, one CRM intake,
the approved catalog and the warehouse settings. A compatibility module
can remain installed if another installed add-on still depends on it.
