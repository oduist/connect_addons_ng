/** @odoo-module */

import {_t} from "@web/core/l10n/translation"
import {registerMessageAction} from "@mail/core/common/message_actions"

async function reply({message, owner}) {
    const {orm, notification, action} = owner.env.services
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
            default_res_model: message.thread?.model ?? message.model,
            default_res_id: message.thread?.id ?? message.res_id,
            default_number_field_name: message.record_name,
            default_recipient_single_number_itf: numbers.from_number,
            default_recipient_single_number: numbers.from_number,
            default_vonage_callerid: numbers.to_number,
            default_composition_mode: "comment",
        },
    })
}

// Odoo 20 ignores actions added to the registry without this function.
registerMessageAction("vonage-sms-reply", {
    condition: ({message}) => message.message_type === "sms",
    icon: "reply",
    name: _t("SMS Reply"),
    onSelected: reply,
    sequence: 120,
})
