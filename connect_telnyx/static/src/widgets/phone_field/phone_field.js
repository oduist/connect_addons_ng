/** @odoo-module **/
"use strict"

import {chooseCallingDevice, mobileDialer} from "@connect_telnyx/widgets/device/call_method"
import { status, usePlugin } from "@odoo/owl";
import {_t} from "@web/core/l10n/translation"
import {PhoneField, phoneField} from "@web/views/fields/phone/phone_field"
import {session} from "@web/session"
import {useService} from "@web/core/utils/hooks"
import { ActionPlugin } from "@web/webclient/actions/action_plugin";

// Odoo 20 has a single phone component and shows its action buttons on forms only.
// A subclass keeps the device choice above provider patches of the base
// PhoneField, whichever module loads last.
export class TelnyxPhoneField extends PhoneField {
    get actionButtons() {
        // Odoo 20: web.FormPhoneField template anchors are gone; the field
        // renders an action-button list instead. Route the standard Call
        // button through the Connect click-to-call dispatcher.
        const buttons = super.actionButtons
        // Keep the native tel link for staff without Connect.
        if (buttons.length && this.telnyxShortcuts.call) {
            buttons[0] = {...buttons[0], href: undefined, onSelected: (ev) => this._onClickCallButton(ev)}
        }
        if (this.value && this.telnyxShortcuts.whatsapp) {
            buttons.push({icon: "chat_bubble", name: _t("WhatsApp via Telnyx"), onSelected: (ev) => this._onClickTelnyxWhatsappMessageButton(ev)})
        }
        return buttons
    }

    setup() {
        super.setup()
        this.action = usePlugin(ActionPlugin)
        this.telnyxOrm = useService("orm")
        this.telnyxDialog = useService("dialog")
    }

    get telnyxShortcuts() {
        const shortcuts = session.connect_telnyx_shortcuts || {}
        // A second composer would link its delivery history to a transient record.
        return ["connect.telnyx.rcs_composer", "connect.telnyx.whatsapp_composer"].includes(this.props?.record?.resModel)
            ? {...shortcuts, whatsapp: false} : shortcuts
    }

    async _onClickCallButton(e) {
        // Asterisk exposes this service only to its click-to-call users with a web phone.
        // This class would hide its handler and send the call to the server instead.
        if (this.env?.services?.connect_asterisk_phone) return super._onClickCallButton(e)
        if (!this.telnyxShortcuts.call) return
        e.preventDefault()
        if (this.telnyxCalling) return
        const input = e.currentTarget?.closest(".o_field_widget")?.querySelector("input")
        // Odoo can reformat the clicked value during onchange. Only a new
        // input event represents another edit, even if it has already saved.
        let edited = false
        const cancel = () => { edited = true }
        input?.addEventListener("input", cancel)
        this.telnyxCalling = true
        try {
            return await this._callTelnyxField(input, () => edited)
        } finally {
            input?.removeEventListener("input", cancel)
            this.telnyxCalling = false
        }
    }

    async _callTelnyxField(input, edited) {
        // The root model may be the parent company of a contact dialog.
        const {record, name} = this.props
        const {resModel, resId} = record
        const sameField = () => !edited() && status(this) === "mounted" && this.props.record === record &&
            this.props.name === name && record.resId === resId
        // Blur queues phone validation before the click. Until onchange returns,
        // record.data can still contain the previous customer's number.
        const previous = record.data[name]
        const clicked = input?.value
        await record.model.mutex.getUnlockedDef()
        if (!sameField() || !record.data[name]) return
        if (input && input.value !== clicked && input.value !== record.data[name]) return
        if (input && clicked !== previous && record.data[name] === previous) return
        const args = [record.data[name], resModel, resId]
        const current = () => sameField() && record.data[name] === args[0]
        // The core connect.settings.originate_call dispatches by the
        // user's click-to-call provider.
        const kwargs = resModel === "hr.employee" ? {telnyx_phone_field: name} : {}
        if (mobileDialer()) {
            const methods = await this.telnyxOrm.call("connect.user", "telnyx_call_methods", [true])
            if (!current()) return
            if (methods.length) {
                const method = await chooseCallingDevice(this.telnyxDialog, args[0], methods, this.telnyxOrm)
                if (!method || !current()) return
                kwargs.telnyx_method = method.id
            }
        }
        const rpc = kwargs.telnyx_method ? "telnyx_originate_selected" : "originate_call"
        const action = await this.telnyxOrm.call("connect.settings", rpc, args, kwargs)
        if (action?.type) {
            return this.action.doAction(action)
        }
    }

    async _onClickTelnyxWhatsappMessageButton(e) {
        e.preventDefault()
        if (!this.telnyxShortcuts.whatsapp) return
        const {record, name} = this.props
        const recordId = record.resId
        const current = id => status(this) === "mounted" && this.props.record === record &&
            this.props.name === name && (!id || record.resId === id)
        if (!await record.save() || !current(recordId) || !record.data[name]) return
        const {resId} = record
        return this.action.doAction(
            {
                type: "ir.actions.act_window",
                target: "new",
                name: _t("Send WhatsApp Message via Telnyx"),
                res_model: "connect.telnyx.whatsapp_composer",
                views: [[false, "form"]],
                context: {
                    active_model: record.resModel,
                    active_id: resId,
                    default_phone: record.data[name],
                },
            },
            {
                onClose: () => {
                    if (current(resId) && !record.dirty) return record.load()
                },
            }
        )
    }
}

phoneField.component = TelnyxPhoneField
