/** @odoo-module **/
import basicFields from "web.basic_fields"
import fieldRegistry from "web.field_registry"
import "web._field_registry"
import {webClient} from "@connect/utils/client"
import {ConnectPhone} from "@connect/utils/phone"

// Odoo 15 forms and lists still use legacy field widgets. Changing the shared
// widget in place keeps the extensions that other modules make of it.
ConnectPhone.include({
    _onClickConnectCall(ev) {
        // Only users whose click-to-call provider is Asterisk get a bus here.
        const bus = webClient.services.connect_asterisk_phone
        if (!bus || this.mode !== "readonly" || !this.value) return this._super(...arguments)
        ev.preventDefault()
        bus.trigger("busPhoneMakeCall", {
            phone: this.value, resModel: this.model, resId: this.res_id,
        })
    },
})

// web._field_registry adds the standard widgets. When it runs after the shared
// widget registered itself, it puts the plain phone link back.
if (fieldRegistry.get("phone") === basicFields.FieldPhone) fieldRegistry.add("phone", ConnectPhone)
