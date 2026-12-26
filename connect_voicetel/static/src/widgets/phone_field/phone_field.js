/** @odoo-module **/
"use strict"

import {patch} from "@web/core/utils/patch"
import {PhoneField} from "@web/views/fields/phone/phone_field"
import {registry} from "@web/core/registry"
import {useService} from "@web/core/utils/hooks"

patch(PhoneField.prototype, {
    get actionButtons() {
        const buttons = super.actionButtons
        if (buttons.length) {
            buttons[0] = {...buttons[0], href: undefined, onSelected: (ev) => this._onClickCallButton(ev)}
        }
        return buttons
    },

    setup() {
        super.setup()
        this.voicetelOrm = useService("orm")
        this.mainPhone = registry.category("main_components").get('mainPhone', null)
    },

    _onClickCallButton(e) {
        e?.preventDefault()
        const {resModel, resId} = this.props.record
        const phone = this.props.record.data[this.props.name]
        if (this.mainPhone) {
            // The JsSIP web phone is active: place the call from the
            // browser (SIP over WSS directly to VoiceTel).
            this.mainPhone.props.bus.trigger('busPhoneMakeCall', {
                phone, resModel, resId,
            })
        } else {
            // VoiceML rings the user's registered SIP devices first.
            return this.voicetelOrm.call(
                "connect.settings", "originate_call",
                [phone, resModel, resId], {})
        }
    },
})
