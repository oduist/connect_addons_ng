/** @odoo-module **/

import { MessageActionList } from "@mail/components/message_action_list/message_action_list"
import { registerPatch } from "@mail/model/model_core"
import { attr } from "@mail/model/model_field"
import { registry } from "@web/core/registry"
import { patch } from "@web/core/utils/patch"

// 16.0 keeps the source document on originThread and uses a component menu.
registerPatch({
    name: "Message",
    fields: { telnyx_can_reply: attr({default: false}) },
    modelMethods: {
        convertData(data) {
            const values = this._super(data)
            if ("telnyx_can_reply" in data) values.telnyx_can_reply = data.telnyx_can_reply
            return values
        },
    },
})

patch(MessageActionList.prototype, "connect.reply", {
    get connectReplies() {
        const source = this.messageActionList.message
        if (!source?.originThread || !["sms", "WhatsApp", "RCS", "MMS"].includes(source.message_type)) return []
        const message = {
            id: source.id, message_type: source.message_type,
            model: source.originThread.model, res_id: source.originThread.id,
            record_name: source.originThread.name, telnyx_can_reply: source.telnyx_can_reply,
            Model: {env: this.env},
        }
        const params = {message, env: this.env, action: this.env.services.action}
        return registry.category("mail.message/actions").getEntries()
            .filter(([key, item]) => key.endsWith("-reply") && item.condition(params))
            .map(([key, item]) => ({key, title: item.title, icon: item.icon, run: () => item.onClick(params)}))
    },
})
