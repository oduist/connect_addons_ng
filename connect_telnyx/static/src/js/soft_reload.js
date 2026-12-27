/** @odoo-module **/

import {registry} from "@web/core/registry"

// The core soft_reload of Odoo 16 reopens the record a form was opened with,
// not the one reached with the pager. Later series export the current record
// first. A full page reload would drop a web phone call.
registry.category("actions").add("connect_telnyx.soft_reload", async env => {
    const controller = env.services.action.currentController
    if (!controller) return
    if (controller.getLocalState) controller.exportedState = controller.getLocalState()
    await env.services.action.restore(controller.jsId)
})
