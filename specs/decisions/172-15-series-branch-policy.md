# 172 — Odoo 15 web client and request compatibility

The Odoo 15 port from #208 targeted the core and Telnyx modules. Their
views use the tree, attrs and legacy chatter syntax. Their browser assets
use OWL 1, the legacy field registry and web.assets_qweb. The web phone
loads the same vendored Telnyx SDK as the other series. Saved records offer Telnyx WhatsApp from
readonly phone fields. Use the messaging menu for composers in place of
the newer Discuss message actions.

OWL 1.4.11 has no t-out, t-portal or .bind suffix for component properties.
Templates use t-esc and the owl.misc.Portal component, and need one root node.
Component.setup runs inside the parent constructor, so it cannot read fields
assigned after super(). Dialogs extend the Dialog class of the web client.
"this" is the component only in event handlers, and a component must render a node.
Legacy form views have their own environment without orm, dialog or notification.
connect/utils/client.js keeps the services of the web client for them.

Odoo 15 consumes form bodies before ir.http dispatch and normally treats
JSON posts as JSON-RPC. A post_load hook captures original request bytes
before form parsing and selects ordinary HTTP dispatch for Telnyx webhook
POSTs. The same Telnyx SDK verifies the original bytes for both encodings.
connect_asterisk has its own hook that selects ordinary HTTP dispatch for
JSON posts from its agent and firewall worker under /asterisk/webhook/ and
/asterisk/api/. Odoo 15 has no soft_reload client action: buttons return
ir.actions.act_window_close, which reloads the current view in place.
Other endpoints keep the standard Odoo dispatch.

The port of the remaining 19.0 providers and integration modules uses
Odoo 15 access checks, native phone validation, the SMS queue and the
mailing trace associated with the original queue entry. Connect supplies a
JSONB field for this series. Existing Memory installs retain their model
and table names through the upgrade-only packages and Hindsight bridges.
Use the 15.0 manifests and migration directories on this branch.

The VoiceTel SDK requires Python 3.10 or newer. Environments running
Python 3.9 cannot install that addon. Helpdesk and Subscriptions require
their respective Enterprise applications.
