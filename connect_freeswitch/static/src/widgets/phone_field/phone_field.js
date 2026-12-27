/** @odoo-module **/
"use strict"

import {useService} from "@web/core/utils/hooks"
import {patch} from "@web/core/utils/patch"
import {PhoneField} from "@web/views/fields/phone/phone_field"

patch(PhoneField.prototype, {

    get actionButtons() {
        // Odoo 20: web.FormPhoneField template anchors are gone; the field
        // renders an action-button list instead. Route the standard Call
        // button through the Connect click-to-call dispatcher.
        const buttons = super.actionButtons
        if (buttons.length) {
            buttons[0] = {...buttons[0], href: undefined, onSelected: (ev) => this._onClickCallButton(ev)}
        }
        return buttons
    },


    setup() {
        super.setup()
        this.action = useService("action")
    },

    async _onClickCallButton(e) {
        e.preventDefault()
        // The request lasts until the user answers the callback. A second
        // click would ring the devices again.
        if (this.fsCalling) return
        this.fsCalling = true
        try {
            return await this._fsOriginateCall()
        } finally {
            this.fsCalling = false
        }
    },

    async _fsOriginateCall() {
        const {record, name} = this.props
        // An edited number reaches record.data only after its onchange.
        await record.model.mutex.getUnlockedDef()
        // Not model.config: in a contact dialog that is still the company form.
        const args = [record.data[name], record.resModel, record.resId]
        const result = await this.env.model.orm.call("connect.settings", "originate_call", args, {})
        if (result?.type) return this.action.doAction(result)
    },
})
