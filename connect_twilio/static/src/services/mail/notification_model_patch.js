/** @odoo-module **/

import {registerPatch} from "@mail/model/model_core"
import {attr} from "@mail/model/model_field"

registerPatch({
    name: "Notification",
    fields: {
        iconClass: attr({
            compute() {
                if (this.notification_type === "WhatsApp") return "fa fa-whatsapp"
                if (this.notification_type === "RCS") return "fa fa-commenting-o"
                return this._super()
            },
        }),
        iconTitle: attr({
            compute() {
                if (this.notification_type === "WhatsApp") return this.env._t("WhatsApp")
                if (this.notification_type === "RCS") return this.env._t("RCS")
                return this._super()
            },
        }),
    },
})
