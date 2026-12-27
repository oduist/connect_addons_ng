/** @odoo-module **/

const { Component } = owl;
const { onWillStart } = owl.hooks;
const { useState } = owl.hooks;
import {sprintf} from "@web/core/utils/strings"
import { registry } from "@web/core/registry"
import { useService } from "@web/core/utils/hooks"
import { _t } from "@web/core/l10n/translation"
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog"

export class OrderComments extends Component {
    static template = "connect_telnyx.OrderComments"
    static props = { "*": true }

    setup() {
        this.orm = useService("orm")
        this.dialog = useService("dialog")
        this.orderId = this.props.action.params.orderId
        this.state = useState({ thread: null, busy: false, error: "", notice: "", body: "" })
        onWillStart(() => this.reload())
    }

    async reload(action = null) {
        const s = this.state
        if (s.busy) return
        Object.assign(s, {busy: true, error: "", notice: ""})
        try {
            if (action) {
                const done = await this.orm.call("connect.telnyx.number.order", action.method,
                    [[this.orderId], ...action.args])
                if (action.method === "send_carrier_reply") {
                    s.body = ""
                    if (done) s.notice = _t("Telnyx accepted the reply.")
                    else s.error = _t("Delivery is uncertain. Check Mission Control. The reply will not be sent again.")
                } else {
                    s.notice = _t("Review saved. No message was sent.")
                }
            }
            s.thread = await this.orm.call("connect.telnyx.number.order", "carrier_comments", [[this.orderId]])
        } catch {
            s.thread = null
            s.error = action ?
                _t("Refresh the conversation and check Mission Control before sending another reply.") :
                _t("The conversation could not be verified. Open this request in Mission Control.")
        } finally {
            s.busy = false
        }
    }

    reply() {
        const { thread, busy, body } = this.state
        if (busy || !thread?.signature || !body.trim()) return
        this.dialog.add(ConfirmationDialog, {
            title: _t("Send to Telnyx Number Operations?"),
            body: sprintf(_t("This reply will leave Odoo. Do not include identity documents or personal information.\n\n%s"), body.trim()),
            confirmLabel: _t("Send to Telnyx"),
            confirm: () => this.reload({
                method: "send_carrier_reply",
                args: [thread.signature, thread.when, body.trim()],
            }),
        })
    }

    acknowledge() {
        const { thread, busy } = this.state
        if (busy || !thread?.can_review) return
        this.dialog.add(ConfirmationDialog, {
            title: _t("Confirm manual review"),
            body: _t("Have you checked the last reply in Mission Control? This allows a new reply. No message will be sent."),
            confirmLabel: _t("I checked the conversation"),
            confirm: () => this.reload({method: "acknowledge_carrier_reply", args: [thread.revision]}),
        })
    }
}
registry.category("actions").add("connect_telnyx.order_comments", OrderComments)
