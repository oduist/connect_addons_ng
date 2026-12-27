/** @odoo-module **/
"use strict"

import {patch} from "@web/core/utils/patch"
import {PhoneField} from "@web/views/fields/phone/phone_field"
import {useService} from "@web/core/utils/hooks"

patch(PhoneField.prototype, "connect_asterisk.phone", {
    setup() {
        this._super(...arguments)
        this.action = useService("action")
    },

    async _onClickCallButton(e) {
        e.preventDefault()
        // Every originate request rings the desk phone again.
        if (this.asteriskCalling) return
        this.asteriskCalling = true
        try {
            const {record, name} = this.props
            const {resModel, resId} = record
            // An edited number reaches record.data only after its onchange. Form and
            // list models differ in Odoo 16, askChanges() is common to both.
            await record.askChanges()
            const phone = record.data[name]
            const bus = this.env.services.connect_asterisk_phone
            if (bus) {
                // The JsSIP web phone is active: place the call from the
                // browser (SIP over WSS directly to Asterisk).
                bus.trigger('busPhoneMakeCall', {
                    phone, resModel, resId,
                })
            } else {
                // No web phone: server-side click-to-call via AMI Originate
                // (rings the user's desk phone first).
                const result = await this.env.services.orm.call(
                    "connect.settings", "originate_call",
                    [phone, resModel, resId], {})
                if (result?.type) return this.action.doAction(result)
            }
        } finally {
            this.asteriskCalling = false
        }
    },
})
