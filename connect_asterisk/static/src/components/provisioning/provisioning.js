/** @odoo-module **/

const { useState } = owl.hooks;
import { Dialog } from "@web/core/dialog/dialog"
import { registry } from "@web/core/registry"
import { _t } from "@web/core/l10n/translation"

/** The Odoo 15 dialog service only accepts subclasses of Dialog. */
class PairingDialog extends Dialog {
    static bodyTemplate = "connect_asterisk.PairingDialog"
    static footerTemplate = "connect_asterisk.PairingFooter"
    static size = "modal-md"
    static props = { close: Function, login: String, password: String, url: String }

    setup() {
        super.setup()
        this.title = _t("Connect a Yealink phone")
        this.state = useState({ visible: false })
    }

    // OWL 1 dialog bodies are subtemplates, where inline handlers cannot use "this".
    toggle() {
        this.state.visible = !this.state.visible
    }
}

registry.category("actions").add("connect_asterisk.pair", async (env, action) => {
    const { url, login, password } = action.params
    delete action.params.password
    await new Promise(resolve => {
        env.services.dialog.add(PairingDialog, { url, login, password }, { onClose: resolve })
    })
    // Reloads the view behind. A full page reload would drop a call held by the web phone.
    return { type: "ir.actions.act_window_close" }
})
