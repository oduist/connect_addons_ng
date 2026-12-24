/** @odoo-module **/
"use strict"

import {chooseCallingDevice, mobileDialer} from "@connect_telnyx/widgets/device/call_method"
import {patch} from "@web/core/utils/patch"
import {PhoneField} from "@web/views/fields/phone/phone_field"
import {useService} from "@web/core/utils/hooks"

patch(PhoneField.prototype, {

    setup() {
        super.setup()
        this.action = useService("action")
        this.telnyxDialog = useService("dialog")
    },

    async _onClickCallButton(e) {
        e.preventDefault()
        const {resModel, resId} = this.props.record.model.config
        const args = [this.props.record.data[this.props.name], resModel, resId]
        // The core connect.settings.originate_call dispatches by the
        // user's click-to-call provider.
        const kwargs = {}
        if (mobileDialer()) {
            const methods = await this.env.model.orm.call("connect.user", "telnyx_call_methods", [true])
            if (methods.length) {
                const method = await chooseCallingDevice(this.telnyxDialog, args[0], methods)
                if (!method) return
                kwargs.telnyx_method = method.id
            }
        }
        const action = await this.env.model.orm.call("connect.settings", "originate_call", args, kwargs)
        if (action?.type === "ir.actions.act_url") {
            return this.action.doAction(action)
        }
    },

    async _onClickTelnyxWhatsappMessageButton(e) {
        e.preventDefault()
        if (!await this.props.record.save()) return
        this.action.doAction(
            {
                type: "ir.actions.act_window",
                target: "new",
                name: "Send WhatsApp Message",
                res_model: "connect.telnyx.whatsapp_composer",
                views: [[false, "form"]],
                context: {
                    active_model: this.props.record.resModel,
                    active_id: this.props.record.resId,
                    default_phone: this.props.record.data[this.props.name],
                },
            },
            {
                onClose: () => {
                    this.props.record.load()
                    this.props.record.model.notify()
                },
            }
        )
    },
})
