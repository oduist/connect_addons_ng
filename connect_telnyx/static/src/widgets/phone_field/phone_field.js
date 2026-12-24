/** @odoo-module **/
"use strict"

import {chooseCallingDevice, mobileDialer} from "@connect_telnyx/widgets/device/call_method"
import {patch} from "@web/core/utils/patch"
import {status} from "@odoo/owl"
import {formPhoneField} from "@web/views/fields/phone/phone_field"
import {useService} from "@web/core/utils/hooks"

// Only web.FormPhoneField has these buttons. Other providers may patch the
// base PhoneField later, but the form must still offer the selected device.
patch(formPhoneField.component.prototype, {

    setup() {
        super.setup()
        this.action = useService("action")
        this.telnyxDialog = useService("dialog")
    },

    async _onClickCallButton(e) {
        e.preventDefault()
        // The root model may be the parent company of a contact dialog.
        const {record, name} = this.props
        const {resModel, resId} = record
        const args = [record.data[name], resModel, resId]
        const current = () => status(this) === "mounted" && this.props.record === record &&
            this.props.name === name && record.resId === resId && record.data[name] === args[0]
        // The core connect.settings.originate_call dispatches by the
        // user's click-to-call provider.
        const kwargs = {}
        if (mobileDialer()) {
            const methods = await this.env.model.orm.call("connect.user", "telnyx_call_methods", [true])
            if (!current()) return
            if (methods.length) {
                const method = await chooseCallingDevice(this.telnyxDialog, args[0], methods)
                if (!method || !current()) return
                kwargs.telnyx_method = method.id
            }
        }
        const action = await this.env.model.orm.call("connect.settings", "originate_call", args, kwargs)
        if (action?.type) {
            return this.action.doAction(action)
        }
    },

    async _onClickTelnyxWhatsappMessageButton(e) {
        e.preventDefault()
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
                name: "Send WhatsApp Message",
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
    },
})
