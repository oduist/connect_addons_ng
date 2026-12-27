/** @odoo-module **/
"use strict"

import {chooseCallingDevice, mobileDialer} from "@connect_telnyx/widgets/device/call_method"
import {_t} from "@web/core/l10n/translation"
import {patch} from "@web/core/utils/patch"
import {status} from "@odoo/owl"
import {registry} from "@web/core/registry"
import "@web/views/fields/phone/phone_field"
import {session} from "@web/session"
import {useService} from "@web/core/utils/hooks"

// Only web.FormPhoneField has these buttons. Other providers may patch the
// base PhoneField later, but the form must still offer the selected device.
const fieldPrototype = registry.category("fields").get("form.phone").prototype

patch(fieldPrototype, "connect_telnyx.phone", {

    setup() {
        this._super(...arguments)
        this.action = useService("action")
        this.telnyxDialog = useService("dialog")
    },

    get telnyxShortcuts() {
        const shortcuts = session.connect_telnyx_shortcuts || {}
        // A second composer would link its delivery history to a transient record.
        return ["connect.telnyx.rcs_composer", "connect.telnyx.whatsapp_composer"].includes(this.props?.record?.resModel)
            ? {...shortcuts, whatsapp: false} : shortcuts
    },

    get telnyxCallLink() {
        // The Twilio extension already renders a shared provider-dispatched link.
        return this.telnyxShortcuts.call && !this.twilioShortcuts
    },

    async _onClickCallButton(e) {
        // Asterisk exposes this service only to its click-to-call users with a web phone.
        // This patch would hide its handler and send the call to the server instead.
        if (this.env?.services?.connect_asterisk_phone) {
            // Asterisk patches the base field and can load after this module.
            return Object.getPrototypeOf(fieldPrototype)._onClickCallButton.call(this, e)
        }
        if (!this.telnyxShortcuts.call) return
        e.preventDefault()
        if (this.telnyxCalling) return
        const input = e.currentTarget?.closest(".o_phone_content")?.querySelector("input")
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
    },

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
        // Form records of Odoo 16 have no model mutex, unlike records in lists.
        await record.askChanges()
        if (!sameField() || !record.data[name]) return
        if (input && input.value !== clicked && input.value !== record.data[name]) return
        if (input && clicked !== previous && record.data[name] === previous) return
        const args = [record.data[name], resModel, resId]
        const current = () => sameField() && record.data[name] === args[0]
        // The core connect.settings.originate_call dispatches by the
        // user's click-to-call provider.
        const kwargs = resModel === "hr.employee" ? {telnyx_phone_field: name} : {}
        if (mobileDialer()) {
            const methods = await this.env.services.orm.call("connect.user", "telnyx_call_methods", [true])
            if (!current()) return
            if (methods.length) {
                const method = await chooseCallingDevice(this.telnyxDialog, args[0], methods, this.env.services.orm)
                if (!method || !current()) return
                kwargs.telnyx_method = method.id
            }
        }
        const rpc = kwargs.telnyx_method ? "telnyx_originate_selected" : "originate_call"
        const action = await this.env.services.orm.call("connect.settings", rpc, args, kwargs)
        if (action?.type) {
            return this.action.doAction(action)
        }
    },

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
                    if (current(resId) && !record.isDirty) return record.load()
                },
            }
        )
    },
})
