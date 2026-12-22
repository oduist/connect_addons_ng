# Verify a Telnyx installation on Odoo 18 or 19

Use the Connect branch that matches your Odoo series. A backport lets an
Odoo 18 database run the same features. It does not convert an Odoo 19
database to 18. Keep the database and filestore on their original series.

## Before the first test

1. Rehearse on an isolated database. For an upgrade, back up the database,
   filestore and current add-ons together. Keep the production callback URLs
   and deployment identity on the original instance.
2. Install the Python requirements from the matching branch. Start Odoo and
   check that the registry, web client and notification service start cleanly.
3. Leave the Telnyx API key empty in a fresh test database. For an isolated
   copy, disable external delivery and scheduled jobs. Keep signature
   verification on. Leave **Sync carrier changes on save** off.
4. Install or upgrade **Connect** and **Connect Telnyx** together. Upgrade
   the installed Connect bridges with them. Use the module list in
   [Upgrade and recovery](upgrade.md) to check optional apps. Install missing
   bridges explicitly after updating the Apps list.
5. Sign in with an ordinary employee account as well as an administrator.
   Use test contacts, a test company and a number reserved for testing.

## Checks without a carrier call

| Open | What to verify |
| --- | --- |
| **Telnyx → Numbers** | Confirm the destination, incoming company, working schedule and ignored flag. Check a holiday, a special opening and a shift crossing midnight in the schedule's time zone. |
| **Telnyx → Call Flows** | Confirm the prompt, timeout, keypad choices, fallback and staff. In **Flow Designer**, open **Preview** and choose **Trace path** with sample data. An existing form-based flow should still use **Form settings**. Leave drafts unpublished. |
| **Telnyx → AI Assistants** | Review the greeting, language, recording policy and allowed tools. Keep each tool off until its own data and permission checks pass. Avoid **Push to Telnyx** and **Call with Assistant** during offline checks. |
| **Sales** on the assistant | With the Sales bridge, check public products and order status separately. With Inventory, check the selected warehouse and delivery option. Verify portal access without a share link. |
| Calls and recordings | An employee can find and open an assigned personal assistant call while the contact is accessible. Withdrawing contact access must also hide that call and recording. A detached assistant recording stays private. |
| Voicemail and callbacks | Check access to personal and assigned shared mailboxes. A member can move a message between folders. Another employee must have no access. Check that the assigned operator can reschedule a callback and cannot delete it. |
| **Documentation** | Open the user and administrator guides. Verify the Telnyx pages and the chapters for each installed bridge. |

An upgrade can turn automatic synchronization off on an installation
without a reviewed account binding. Investigate this before enabling edits
that change carrier settings. No synchronization is required to run the
offline checks above.

## Before accepting live calls

Use an authorized test account and a dedicated number. Review the proposed
account changes, public HTTPS address, webhook signatures and any shared
messaging settings. Confirm the recording policy and expected charges.
Only apply changes intended for this instance.

1. Check busy, unanswered and unregistered phones separately. Confirm
   which endpoint rang and where the caller went.
2. For a private employee invitation, check refusal and silence first.
   Speak to the assistant again after each attempt. On acceptance, verify
   audio in both directions. The caller must not hear the private prompt.
3. Ask for a callback and accept it once. Check the assigned employee,
   reason and time in Odoo. Repeat with a caller who declines.
4. For order status, require the signed-in buyer's one-time approval.
   Confirm that declining, expiry, loss of access and a second read all
   block disclosure. Test delivery consent separately if Inventory is used.

The [Odoo 19 voice acceptance report](voice-acceptance.md) describes the
carrier and devices used for those calls. Passing an offline check on Odoo 18
does not certify a particular SIP device, network or Telnyx account.

If any check fails, keep traffic on the previous deployment. Restore the
matching code, database and filestore together. Check the carrier's routing
separately because restoring Odoo cannot undo a remote assignment.
