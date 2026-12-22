/** @odoo-module **/

import { Component, onWillStart, proxy, usePlugin, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry"
import { useService } from "@web/core/utils/hooks"
import { _t } from "@web/core/l10n/translation"
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog"
import { ActionManagerPlugin } from "@web/webclient/actions/action_plugin";

export class TelnyxSyncReview extends Component {
    static template = "connect_telnyx.SyncReview"
    props = useProps()

    setup() {
        this.orm = useService("orm")
        this.action = usePlugin(ActionManagerPlugin)
        this.dialog = useService("dialog")
        this.state = proxy({ plan: null, pending: false, error: "", notice: "" })
        onWillStart(() => this.refresh())
    }

    async refresh(action = null) {
        if (this.state.pending) return
        const plan = this.state.plan
        Object.assign(this.state, {pending: true, error: "", notice: ""})
        try {
            if (action) {
                await this.orm.call("connect.settings", "telnyx_confirm_sync", [plan.when, plan.signature, action])
                this.state.notice = action === "authorize" ?
                    _t("Database authorized. No carrier resources were changed.") : _t("Account synchronization finished.")
            }
            this.state.plan = await this.orm.call("connect.settings", "telnyx_review_sync", [])
        } catch (e) {
            this.state.error = e.data?.message || _t("Cannot verify the current Telnyx inventory. Check the connection.")
            this.state.plan = null
        } finally {
            this.state.pending = false
        }
    }

    confirm(action) {
        const approve = action === "authorize"
        this.dialog.add(ConfirmationDialog, {
            title: approve ? _t("Authorize this database") : _t("Apply reviewed changes"),
            body: approve ?
                _t("Authorize provisioning for this database and API URL? This saves a local binding. Automatic sync, periodic checks and paid number operations will be switched off.") :
                _t("Update the account routes shown below? This can redirect calls and messages from another installation. Ignored numbers keep their assignments."),
            confirmLabel: approve ? _t("Authorize") : _t("Apply changes"),
            confirm: () => this.refresh(action),
        })
    }
}
registry.category("actions").add("connect_telnyx.sync_review", TelnyxSyncReview)
