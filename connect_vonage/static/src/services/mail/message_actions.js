/** @odoo-module */

import {_t} from "@web/core/l10n/translation"
import {registry} from "@web/core/registry"

export const messageActionsRegistry = registry.category("mail.message/actions")

// Odoo 17 passes the component. Its message model stores `message_type` as
// `type` and `record_name` as the name of the origin thread.
async function reply({env, message}) {
    const {orm, notification, action} = env.services
    const numbers = await orm.call("mail.message", "get_message_numbers", [message.id])

    if (!numbers) {
        notification.add(_t("You can't reply to this message!"), {type: "danger"})
        return
    }

    return action.doAction({
        type: "ir.actions.act_window",
        target: "new",
        name: _t("Send Message"),
        res_model: "sms.composer",
        views: [[false, "form"]],
        context: {
            default_res_model: message.model,
            default_res_id: message.res_id,
            default_number_field_name: message.originThread?.name,
            default_recipient_single_number_itf: numbers.from_number,
            default_recipient_single_number: numbers.from_number,
            default_vonage_callerid: numbers.to_number,
            default_composition_mode: "comment",
        },
    })
}

messageActionsRegistry
    .add("vonage-sms-reply", {
        condition: ({message}) => message.type === "sms",
        icon: "fa fa-mail-reply",
        title: _t("SMS Reply"),
        onClick: reply,
        sequence: 120,
    })
