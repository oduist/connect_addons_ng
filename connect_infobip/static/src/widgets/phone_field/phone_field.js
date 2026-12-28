/** @odoo-module **/
import basicFields from "web.basic_fields"
import fieldRegistry from "web.field_registry"
import "web._field_registry"
import {_t} from "@web/core/l10n/translation"
import {user} from "@connect/utils/client"
import {ConnectPhone} from "@connect/utils/phone"

// Odoo 15 forms still use legacy field widgets. The shared widget already places
// calls through the user's provider. Changing it in place keeps the extensions
// that other modules make of it.
ConnectPhone.include({
    _renderReadonly() {
        const rendered = this._super(...arguments)
        if (!this.value || !this.res_id || this.viewType !== "form") return rendered
        // Only Connect users may open the composer. The answer is cached.
        const allowed = user.hasGroup("connect.group_user").catch(() => false)
        return Promise.all([allowed, rendered]).then(([isConnectUser]) => {
            if (!isConnectUser) return
            const link = $("<a/>", {
                href: "#", title: _t("Send WhatsApp Message"),
                class: "ml-3 d-inline-flex align-items-center o_field_phone_infobip_whatsapp",
            }).append($("<i/>", {class: "fa fa-whatsapp"}),
                $("<small/>", {class: "font-weight-bold ml-1", text: "Message"}))
            link.on("click", (ev) => this._onClickInfobipWhatsapp(ev))
            // The SMS link of Odoo is added beside the field in the same way.
            this.$el = this.$el.add(link)
        })
    },

    _onClickInfobipWhatsapp(ev) {
        ev.preventDefault()
        // A click on a readonly field would start editing the form.
        ev.stopPropagation()
        return this.do_action({
            type: "ir.actions.act_window",
            target: "new",
            name: _t("Send WhatsApp Message"),
            res_model: "connect.infobip.whatsapp_composer",
            views: [[false, "form"]],
            context: {
                active_model: this.model,
                active_id: this.res_id,
                default_phone: this.value,
            },
        }, {on_close: () => this.trigger_up("reload")})
    },
})

// web._field_registry adds the standard widgets. When it runs after the shared
// widget registered itself, it puts the plain phone link back.
if (fieldRegistry.get("phone") === basicFields.FieldPhone) fieldRegistry.add("phone", ConnectPhone)
