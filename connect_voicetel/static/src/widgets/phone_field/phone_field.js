/** @odoo-module **/
"use strict"

import {patch} from "@web/core/utils/patch"
import {PhoneField} from "@web/views/fields/phone/phone_field"
import {useService} from "@web/core/utils/hooks"

patch(PhoneField.prototype, "connect_voicetel.phone", {
    setup() {
        this._super(...arguments)
        this.action = useService("action")
    },

    async _onClickCallButton(e) {
        // This patch hides the Asterisk one, which serves users of that web phone.
        if (!this.env.services.connect_voicetel_phone && this.env.services.connect_asterisk_phone) {
            return this._super(e)
        }
        e.preventDefault()
        // Every originate request rings the desk phone again.
        if (this.voicetelCalling) return
        this.voicetelCalling = true
        try {
            const {record, name} = this.props
            const {resModel, resId} = record
            // An edited number reaches record.data only after its onchange. Form and
            // list models differ in Odoo 16, askChanges() is common to both.
            await record.askChanges()
            const phone = record.data[name]
            const bus = this.env.services.connect_voicetel_phone
            if (bus?.phoneRegistered) {
                // The JsSIP web phone is active: place the call from the
                // browser (SIP over WSS directly to VoiceTel).
                bus.trigger('busPhoneMakeCall', {
                    phone, resModel, resId,
                })
            } else {
                // No registered web phone: server-side click-to-call through
                // the user's provider (rings the user's desk phone first).
                const result = await this.env.services.orm.call(
                    "connect.settings", "originate_call",
                    [phone, resModel, resId], {})
                if (result?.type) return this.action.doAction(result)
            }
        } finally {
            this.voicetelCalling = false
        }
    },
})
