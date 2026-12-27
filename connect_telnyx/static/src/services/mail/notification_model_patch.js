/** @odoo-module **/

import {registerPatch} from "@mail/model/model_core"

// Patch an existing field with a plain object. attr() adds attributes that
// Odoo 16 refuses here, and the error stops the whole messaging service.
registerPatch({
    name: "Notification",
    fields: {
        iconClass: {
            compute() {
                if (this.notification_type === "WhatsApp") return "fa fa-whatsapp"
                if (this.notification_type === "RCS") return "fa fa-commenting-o"
                return this._super()
            },
        },
        iconTitle: {
            compute() {
                if (this.notification_type === "WhatsApp") return this.env._t("WhatsApp")
                if (this.notification_type === "RCS") return this.env._t("RCS")
                return this._super()
            },
        },
    },
})
