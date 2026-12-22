/** @odoo-module **/
"use strict"

import {patch} from "@web/core/utils/patch"
import {PhoneField} from "@web/views/fields/phone/phone_field"
import {registry} from "@web/core/registry"

patch(PhoneField.prototype, {
    _onClickCallButton(e) {
        e.preventDefault()
        const {resModel, resId} = this.props.record.model.config
        const phone = this.props.record.data[this.props.name]
        // Looked up on click, not in setup(): the phone service registers
        // the web phone only after its settings RPCs return, which can be
        // after the first form has rendered.
        const mainPhone = registry.category("main_components").get('voicetelMainPhone', null)
        if (mainPhone) {
            // The JsSIP web phone is active: place the call from the
            // browser (SIP over WSS directly to VoiceTel).
            mainPhone.props.bus.trigger('busPhoneMakeCall', {
                phone, resModel, resId,
            })
        } else if (super._onClickCallButton) {
            // Another telephony module patched the field before this one
            // and may have its own web phone for this user: let it decide.
            return super._onClickCallButton(e)
        } else {
            // No web phone: server-side click-to-call through the VoiceML
            // REST API (rings the user's registered devices first).
            this.env.model.orm.call(
                "connect.settings", "originate_call",
                [phone, resModel, resId], {})
        }
    },
})
