/** @odoo-module **/
"use strict"

import {patch} from "@web/core/utils/patch"
import {PhoneField} from "@web/views/fields/phone/phone_field"
import {useService} from "@web/core/utils/hooks"

patch(PhoneField.prototype, {
    setup() {
        super.setup()
        this.voicetelAction = useService("action")
    },

    async _onClickCallButton(e) {
        e.preventDefault()
        const {resModel, resId} = this.props.record.model.config
        const phone = this.props.record.data[this.props.name]
        // Read on click: the phone service resolves after its settings RPCs
        // and returns the bus only for a user whose click-to-call provider
        // is VoiceTel and whose browser phone is running.
        const bus = this.env.services.connect_voicetel_phone
        if (bus) {
            // The JsSIP web phone is active: place the call from the
            // browser (SIP over WSS directly to VoiceTel).
            bus.trigger('busPhoneMakeCall', {
                phone, resModel, resId,
            })
        } else if (super._onClickCallButton) {
            // Another telephony module patched the field before this one
            // and may have its own web phone for this user: let it decide.
            return super._onClickCallButton(e)
        } else {
            // No web phone: server-side click-to-call through the provider
            // the user is set to (rings the registered devices first).
            const result = await this.env.model.orm.call(
                "connect.settings", "originate_call",
                [phone, resModel, resId], {})
            if (result?.type) return this.voicetelAction.doAction(result)
        }
    },
})
