/** @odoo-module **/

import { Component, onWillDestroy, proxy, t, usePlugin, useProps } from "@odoo/owl";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog"
import { ManualCall } from "@connect_telnyx/components/agenda/agenda"
import { Dialog } from "@web/core/dialog/dialog"
import { SelectCreateDialog } from "@web/views/view_dialogs/select_create_dialog"
import { useService } from "@web/core/utils/hooks"
import { deserializeDateTime, formatDateTime } from "@web/core/l10n/dates"
import { _t } from "@web/core/l10n/translation"
import { beginCheck } from "./verification"
import { ActionPlugin } from "@web/webclient/actions/action_plugin";

export class NumberCard extends Component {
    static template = "connect_telnyx.NumberCard"
    static components = { Dialog }
    props = useProps({ close: t.function(), card: t.object(), call: t.function(), busy: t.boolean() })

    setup() {
        this.orm = useService("orm")
        this.action = usePlugin(ActionPlugin)
        this.dialog = useService("dialog")
        this.state = proxy({card: this.props.card, check: null, working: false, notice: "",
            channel: this.props.card.verifyChannels?.[0] || "sms"})
        this.channelNames = {sms: _t("SMS"), whatsapp: _t("WhatsApp"), call: _t("Voice call")}
        this.verificationOrm = this.env.services.orm
        onWillDestroy(() => {
            this.closed = true
            const ref = this.state.check?.reference
            if (ref) this.verificationOrm.call("connect.user", "telnyx_cancel_verification", [ref]).catch(() => {})
        })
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
        this.state.channel = this.state.card.verifyChannels?.[0] || "sms"
    }

    manual() {
        const {number, partner} = this.state.card
        this.dialog.add(ManualCall, {number, partnerId: partner?.id, saved: () => this.reload()})
    }

    async documentAction(doc, create = false) {
        const {id} = this.state.card.partner
        if (this.state.card.verifyDocuments && !create) {
            if (this.state.check || this.state.working) return
            const selection = await this.orm.call("connect.user", "telnyx_verification_selection", [id, doc.key])
            this.dialog.add(SelectCreateDialog, {
                title: doc.label, resModel: selection.model, domain: selection.domain,
                multiSelect: false, noCreate: true,
                onSelected: ([target]) => this.confirmCheck(id, doc, target),
            })
            return
        }
        const action = await this.orm.call("connect.user", "telnyx_contact_action", [id, doc.key, create])
        if (action.domain) {
            this.dialog.add(SelectCreateDialog, {
                title: doc.label, resModel: action.model, domain: action.domain, context: {active_test: true},
                multiSelect: false, noCreate: true,
                onSelected: ([key]) => { this.open(action.model, key) },
            })
        } else {
            return this.open(action.model, action.id, action.context)
        }
    }

    confirmCheck(partner, doc, target) {
        if (this.closed || !target || this.state.working || this.state.check) return
        const channel = this.state.channel
        const consent = {
            sms: _t("Has the caller asked to open this record and agreed to receive an SMS code?"),
            whatsapp: _t("Has the caller asked to open this record and agreed to receive the code on WhatsApp?"),
            call: _t("Has the caller asked to open this record and agreed to a second, private voice call? They must be able to take it without ending this call or playing the code aloud."),
        }
        const confirmLabel = {
            sms: _t("Send verification text"),
            whatsapp: _t("Send WhatsApp code"),
            call: _t("Request verification call"),
        }
        if (!Object.hasOwn(consent, channel)) return
        this.dialog.add(ConfirmationDialog, {
            title: _t("Confirm access to the caller's phone"),
            body: consent[channel] + " " + _t("Telnyx may charge for delivery. Never ask for the code."),
            confirmLabel: confirmLabel[channel],
            confirm: () => beginCheck(this, partner, doc, target, channel),
            cancel: () => {},
        })
    }

    async finishCheck(cancel = false) {
        const check = this.state.check
        if (!check || this.state.working) return
        this.state.working = true
        try {
            const method = cancel ? "telnyx_cancel_verification" : "telnyx_open_verified"
            const result = await this.orm.call("connect.user", method, [check.reference])
            if (check !== this.state.check || this.closed) return
            if (result.waiting) {
                this.state.notice = _t("Waiting for the caller. The code expires after five minutes.")
                return
            }
            this.state.check = null
            this.state.notice = ""
            if (!cancel) await this.open(result.model, result.id)
        } finally {
            this.state.working = false
        }
    }

    compose(sms) {
        const {id} = this.state.card.partner
        const context = {active_model: "res.partner", active_id: id, active_ids: [id]}
        if (sms) {
            return this.open("sms.composer", false, {
                ...context, default_res_model: "res.partner", default_res_id: id,
                default_recipient_single_number_itf: this.state.card.number,
            })
        }
        return this.open("mail.compose.message", false, {
            ...context, default_model: "res.partner", default_res_ids: [id],
            default_partner_ids: [[6, 0, [id]]], default_composition_mode: "comment",
        })
    }
}
