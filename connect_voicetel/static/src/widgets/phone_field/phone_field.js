/** @odoo-module **/
"use strict"

import {patch} from "@web/core/utils/patch"
import {PhoneField} from "@web/views/fields/phone/phone_field"
import {useService} from "@web/core/utils/hooks"

patch(PhoneField.prototype, {
    get actionButtons() {
        // The Odoo 20 phone field renders actions instead of FormPhoneField.
        const buttons = super.actionButtons
        if (buttons.length) {
            buttons[0] = {...buttons[0], href: undefined, onSelected: (ev) => this._onClickCallButton(ev)}
        }
        return buttons
    },

    setup() {
        super.setup()
        this.action = useService("action")
        this.voicetelOrm = useService("orm")
    },

    async _onClickCallButton(e) {
        // This patch hides the Asterisk one, which serves users of that web phone.
        if (!this.env.services.connect_voicetel_phone && this.env.services.connect_asterisk_phone) {
            return super._onClickCallButton(e)
        }
        e?.preventDefault()
        // Every originate request rings the desk phone again.
        if (this.voicetelCalling) return
        this.voicetelCalling = true
        try {
            // The root model may be the parent company of a contact dialog.
            const {record, name} = this.props
            const {resModel, resId} = record
            // An edited number reaches record.data only after its onchange.
            await record.model.mutex.getUnlockedDef()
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
                const result = await this.voicetelOrm.call(
                    "connect.settings", "originate_call",
                    [phone, resModel, resId], {})
                if (result?.type) return this.action.doAction(result)
            }
        } finally {
            this.voicetelCalling = false
        }
    },
})
