/** @odoo-module */

import {Notification} from "@mail/core/common/notification_model"
import {_t} from "@web/core/l10n/translation"
import {patch} from "@web/core/utils/patch"

patch(Notification.prototype, {
    get icon() {
        if (this.notification_type === "WhatsApp") {
            return "oi_whatsapp"
        }
        if (this.notification_type === "RCS") {
            return "mode_comment"
        }
        return super.icon
    },
    get label() {
        if (this.notification_type === "WhatsApp") {
            return _t("WhatsApp")
        }
        if (this.notification_type === "RCS") {
            return _t("RCS")
        }
        return super.label
    },
})
