/** @odoo-module **/
import {webClient} from "@connect/utils/client"
import {ConnectPhone} from "@connect/utils/phone"
import fieldRegistry from "web.field_registry"
// Odoo registers its own fields here. Loaded later, it would replace this one.
import "web._field_registry"

// Keep the phone actions independent of the legacy field's DOM and lifecycle.
export const formPhoneField = {component: class PhoneActions {}}
export function patch(target, methods) {
    Object.defineProperties(target, Object.getOwnPropertyDescriptors(methods))
}
export function status(actions) {
    return actions.widget.isDestroyed() || actions.widget.phoneActions !== actions ? "destroyed" : "mounted"
}

fieldRegistry.add("phone", ConnectPhone.extend({
    events: Object.assign({}, ConnectPhone.prototype.events, {
        "click .o_telnyx_whatsapp": "_onClickTelnyxWhatsapp",
    }),
    _renderReadonly() {
        this._super(...arguments)
        // owl.Component.env belongs to the legacy client and has none of these services.
        const {services} = webClient
        const record = {
            resModel: this.model, resId: this.res_id, data: this.recordData,
            // A readonly form has no pending edits.
            askChanges: () => Promise.resolve(),
            // Readonly values are already persisted by the form controller.
            save: () => Boolean(this.res_id && this.mode === "readonly"),
            load: () => this.trigger_up("reload"),
        }
        this.phoneActions = Object.assign(new formPhoneField.component(), {
            widget: this, props: {name: this.name, record},
            action: services.action, telnyxDialog: services.dialog, env: {model: {orm: services.orm}},
        })
        if (this.value && this.res_id && this.phoneActions.telnyxShortcuts.whatsapp) {
            $("<button/>", {type: "button", class: "btn btn-link o_telnyx_whatsapp",
                text: "Telnyx WhatsApp", title: "Send WhatsApp Message via Telnyx"}).appendTo(this.$el)
        }
    },
    _onClickConnectCall(ev) {
        if (this.mode === "readonly" && this.phoneActions) return this.phoneActions._onClickCallButton(ev)
    },
    _onClickTelnyxWhatsapp(ev) {
        return this.phoneActions._onClickTelnyxWhatsappMessageButton(ev)
    },
}))
