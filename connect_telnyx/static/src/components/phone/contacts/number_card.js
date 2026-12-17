/** @odoo-module **/

import { Component, useState } from "@odoo/owl"
import { ManualCall } from "@connect_telnyx/components/agenda/agenda"
import { Dialog } from "@web/core/dialog/dialog"
import { useService } from "@web/core/utils/hooks"
import { deserializeDateTime, formatDateTime } from "@web/core/l10n/dates"
import { _t } from "@web/core/l10n/translation"

export class NumberCard extends Component {
    static template = "connect_telnyx.NumberCard"
    static components = { Dialog }
    static props = { close: Function, card: Object, call: Function, busy: Boolean }

    setup() {
        this.orm = useService("orm")
        this.action = useService("action")
        this.dialog = useService("dialog")
        this.state = useState({card: this.props.card})
        this.title = _t("Number details")
    }

    when(value) {
        return value ? formatDateTime(deserializeDateTime(value)) : ""
    }

    call() {
        this.props.close()
        this.props.call(this.state.card.number)
    }

    open(model, id, context = {}) {
        return this.action.doAction({
            type: "ir.actions.act_window", res_model: model, res_id: id || false, context,
            views: [[false, "form"]], target: "new",
        }, {onClose: () => this.reload()})
    }

    async reload() {
        const {number, partner} = this.state.card
        this.state.card = await this.orm.call("connect.user", "telnyx_number_card", [number, partner?.id || false])
    }

    manual() {
        const {number, partner} = this.state.card
        this.dialog.add(ManualCall, {number, partnerId: partner?.id, saved: () => this.reload()})
    }

    compose(sms) {
        const {id} = this.state.card.partner
        const context = {active_model: "res.partner", active_id: id, active_ids: [id]}
        if (sms) {
            return this.open("sms.composer", false, {...context, default_res_model: "res.partner", default_res_id: id})
        }
        return this.open("mail.compose.message", false, {
            ...context, default_model: "res.partner", default_res_ids: [id],
            default_partner_ids: [[6, 0, [id]]], default_composition_mode: "comment",
        })
    }
}
