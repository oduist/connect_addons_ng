/** @odoo-module **/
"use strict"

import {patch} from "@web/core/utils/patch"
import {PhoneField} from "@web/views/fields/phone/phone_field"
import {useService} from "@web/core/utils/hooks"

patch(PhoneField.prototype, "connect_vonage.phone", {

    setup() {
        this._super(...arguments)
        this.action = useService("action")
    },

    async _onClickCallButton(e) {
        // Asterisk exposes this service only to its click-to-call users with a web phone.
        // This patch would hide its handler and send the call to the server instead.
        if (this.env.services?.connect_asterisk_phone) return this._super(...arguments)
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
        // An edited number reaches record.data only after its onchange. Form and
        // list models differ in Odoo 16, askChanges() is common to both.
        await record.askChanges()
        const args = [record.data[name], record.resModel, record.resId]
        const result = await this.env.services.orm.call("connect.settings", "originate_call", args, {})
        if (result?.type) return this.action.doAction(result)
    },
})
