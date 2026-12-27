/** @odoo-module **/
import basicFields from "web.basic_fields"
import fieldRegistry from "web.field_registry"

export const ConnectPhone = basicFields.FieldPhone.extend({
    events: Object.assign({}, basicFields.FieldPhone.prototype.events, {
        "click a[href^='tel:']": "_onClickConnectCall",
    }),

    async _onClickConnectCall(ev) {
        if (this.mode !== "readonly" || !this.value) return
        ev.preventDefault()
        if (this.calling) return
        this.calling = true
        try {
            const action = await this._rpc({
                model: "connect.settings",
                method: "originate_call",
                args: [this.value, this.model, this.res_id],
            })
            if (action && action.type) return this.do_action(action)
        } finally {
            this.calling = false
        }
    },
})
fieldRegistry.add("phone", ConnectPhone)
