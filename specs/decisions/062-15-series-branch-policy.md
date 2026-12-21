# 062 — Odoo 15 web client and request compatibility

The Odoo 15 port from #208 targeted the core and Telnyx modules. Their
views use the tree, attrs and legacy chatter syntax. Their browser assets
use OWL 1, the legacy field registry and web.assets_qweb. The web phone
loads the same vendored Telnyx SDK as the other series. The inline WhatsApp
phone-field button and the newer Discuss message actions are absent on 15.
Use the Telnyx messaging menu for the composers.

Odoo 15 consumes form bodies before ir.http dispatch and normally treats
JSON posts as JSON-RPC. A post_load hook captures original request bytes
before form parsing and selects ordinary HTTP dispatch for Telnyx webhook
POSTs. The same Telnyx SDK verifies the original bytes for both encodings.
Other endpoints keep the standard Odoo dispatch.

The BSL release updates all addon manifests. The compatibility changes and
Odoo 15 runtime tests in this port cover connect and connect_telnyx.
