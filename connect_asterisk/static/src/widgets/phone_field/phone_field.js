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
        const {resModel, resId} = this.props.record
        const phone = this.props.record.data[this.props.name]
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
    },
})
