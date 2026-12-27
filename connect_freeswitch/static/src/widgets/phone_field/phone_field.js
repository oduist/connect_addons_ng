/** @odoo-module **/
"use strict"

import {useService} from "@web/core/utils/hooks"
import {patch} from "@web/core/utils/patch"
import {PhoneField} from "@web/views/fields/phone/phone_field"

patch(PhoneField.prototype, "connect_freeswitch.phone", {

    setup() {
        this._super(...arguments)
        this.action = useService("action")
    },

    async _onClickCallButton(e) {
        e.preventDefault()
        const {record, name} = this.props
        // An edited number reaches record.data only after its onchange.
        await record.askChanges()
        const args = [record.data[name], record.resModel, record.resId]
        const result = await this.env.services.orm.call("connect.settings", "originate_call", args, {})
        if (result?.type) return this.action.doAction(result)
    },
})
