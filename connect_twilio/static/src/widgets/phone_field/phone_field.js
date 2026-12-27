/** @odoo-module **/
"use strict"

import {patch} from "@web/core/utils/patch"
import {PhoneField} from "@web/views/fields/phone/phone_field"
import {useService} from "@web/core/utils/hooks"
import {user} from "@web/core/user"
import {session} from "@web/session"

patch(PhoneField.prototype, {

    setup() {
        super.setup()
        this.action = useService("action")
    },

    get twilioShortcuts() {
        return session.connect_twilio_shortcuts || {}
    },

    async _onClickCallButton(e) {
        e.preventDefault()
        // Not model.config: in a contact dialog that is still the company form.
        const {resModel, resId} = this.props.record
        const args = [this.props.record.data[this.props.name], resModel, resId]
        const result = await this.env.model.orm.call("connect.settings", "originate_call", args, {})
        if (result?.type) return this.action.doAction(result)
    },

    async _onClickWhatsappCallButton(e) {
        e.preventDefault()
        const record = this.props.record
        const args = [record.data[this.props.name], record.resModel, record.resId]
        await this.env.model.orm.call("connect.settings", "originate_twilio_whatsapp", args)
    },

    async _onClickWhatsappMessageButton(e){
        e.preventDefault()
        // save() resolves to false when the form is invalid.
        if (await this.props.record.save() === false) return
        this.action.doAction(
            {
                type: "ir.actions.act_window",
                target: "new",
                name: "Send WhatsApp Message",
                res_model: "connect.whatsapp_composer",
                views: [[false, "form"]],
                context: {
                    ...user.context,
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
    }
})
