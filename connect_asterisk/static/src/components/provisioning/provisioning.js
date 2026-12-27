/** @odoo-module **/

import { Component, proxy, t, useProps } from "@odoo/owl"
import { Dialog } from "@web/core/dialog/dialog"
import { registry } from "@web/core/registry"
import { _t } from "@web/core/l10n/translation"

class PairingDialog extends Component {
    static template = "connect_asterisk.PairingDialog"
    static components = { Dialog }
    props = useProps({ close: t.function(), login: t.string(), password: t.string(), url: t.string() })

    setup() {
        this.title = _t("Connect a Yealink phone")
        this.state = proxy({ visible: false })
    }
}

registry.category("actions").add("connect_asterisk.pair", async (env, action) => {
    const { url, login, password } = action.params
    delete action.params.password
    await new Promise(resolve => {
        env.services.dialog.add(PairingDialog, { url, login, password }, { onClose: resolve })
    })
    // A full page reload would drop a call held by the web phone.
    return { type: "ir.actions.client", tag: "soft_reload" }
})
