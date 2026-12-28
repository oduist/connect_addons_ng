/** @odoo-module **/
"use strict"

import {patch} from "@web/core/utils/patch"
import {PhoneField} from "@web/views/fields/phone/phone_field"
import {useService} from "@web/core/utils/hooks"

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
        // Asterisk exposes this service only to its click-to-call users with a web phone.
        // This patch would hide its handler and send the call to the server instead.
        if (this.env.services?.connect_asterisk_phone) return super._onClickCallButton(e)
        e.preventDefault()
        // A second click would ring the web phone again.
        if (this.vonageCalling) return
        this.vonageCalling = true
        try {
            return await this._vonageOriginateCall()
        } finally {
            this.vonageCalling = false
        }
    },

    async _vonageOriginateCall() {
        const {record, name} = this.props
        // An edited number reaches record.data only after its onchange.
        await record.model.mutex.getUnlockedDef()
        // Not model.config: in a contact dialog that is still the company form.
        const args = [record.data[name], record.resModel, record.resId]
        const result = await this.env.model.orm.call("connect.settings", "originate_call", args, {})
        if (result?.type) return this.action.doAction(result)
    },
})
