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
        e.preventDefault()
        const {resModel, resId} = this.props.record
        const args = [this.props.record.data[this.props.name], resModel, resId]
        const result = await this.env.services.orm.call("connect.settings", "originate_call", args, {})
        if (result?.type) return this.action.doAction(result)
    },
})
