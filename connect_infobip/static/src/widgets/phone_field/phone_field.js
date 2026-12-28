/** @odoo-module **/
"use strict"

import {_t} from "@web/core/l10n/translation"
import {patch} from "@web/core/utils/patch"
import {PhoneField} from "@web/views/fields/phone/phone_field"
import {useService} from "@web/core/utils/hooks"
import {onWillStart} from "@odoo/owl"

patch(PhoneField.prototype, "connect_infobip.phone", {

    setup() {
        this._super(...arguments)
        this.action = useService("action")
        const user = useService("user")
        this.infobipConnectUser = false
        onWillStart(async () => {
            // Only Connect users may open the composer. The answer is cached.
            this.infobipConnectUser = await user.hasGroup("connect.group_user")
        })
    },

    get infobipWhatsapp() {
        // A second composer would link its history to a transient record.
        return this.infobipConnectUser &&
            this.props.record.resModel !== "connect.infobip.whatsapp_composer"
    },

    get infobipCallLink() {
        // Twilio and Telnyx already render the same provider-dispatched link.
        return !this.twilioShortcuts && !this.telnyxCallLink
    },

    async _onClickCallButton(e) {
        // Asterisk exposes this service only to its click-to-call users with a web phone.
        // This patch would hide its handler and send the call to the server instead.
        if (this.env.services?.connect_asterisk_phone) return this._super(e)
        e.preventDefault()
        // Every originate request rings the user's devices again.
        if (this.infobipCalling) return
        this.infobipCalling = true
        try {
            return await this._infobipOriginateCall()
        } finally {
            this.infobipCalling = false
        }
    },

    async _infobipOriginateCall() {
        const {record, name} = this.props
        // An edited number reaches record.data only after its onchange. Form and
        // list models differ in Odoo 16, askChanges() is common to both.
        await record.askChanges()
        // Not model.config: in a contact dialog that is still the company form.
        const args = [record.data[name], record.resModel, record.resId]
        // The core connect.settings.originate_call dispatches by the
        // user's click-to-call provider.
        const result = await this.env.services.orm.call("connect.settings", "originate_call", args, {})
        if (result?.type) return this.action.doAction(result)
    },

    async _onClickInfobipWhatsappMessageButton(e) {
        e.preventDefault()
        // save() resolves to false when the form is invalid.
        if (await this.props.record.save() === false) return
        this.action.doAction(
            {
                type: "ir.actions.act_window",
                target: "new",
                name: _t("Send WhatsApp Message"),
                res_model: "connect.infobip.whatsapp_composer",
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
