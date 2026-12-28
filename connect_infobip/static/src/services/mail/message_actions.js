/** @odoo-module */

import {_t} from "@web/core/l10n/translation"
import {registerMessageAction} from "@mail/core/common/message_actions"

function replyAction({title, icon, sequence, channel, buildAction}) {
    async function onSelected({message, owner}) {
        const {orm, notification, action} = owner.env.services
        const numbers = await orm.call("mail.message", "get_message_numbers", [message.id])
        if (!numbers) {
            notification.add(_t("You can't reply to this message!"), {type: "danger"})
            return
        }
        const {context, ...values} = buildAction(message, numbers)
        return action.doAction({
            type: "ir.actions.act_window",
            target: "new",
            views: [[false, "form"]],
            ...values,
            context: {
                default_res_model: message.thread?.model ?? message.model,
                default_res_id: message.thread?.id ?? message.res_id,
                ...context,
            },
        })
    }

    return {
        condition: ({message}) => message.message_type === channel,
        icon,
        sequence,
        name: title,
        onSelected,
    }
}

// Odoo 20 ignores actions added to the registry without this function.
registerMessageAction("infobip-sms-reply", replyAction({
    title: _t("SMS Reply"),
    icon: "reply",
    sequence: 120,
    channel: "sms",
    buildAction: (message, numbers) => ({
        name: _t("Send Message"),
        res_model: "sms.composer",
        context: {
            default_number_field_name: message.record_name,
            default_recipient_single_number_itf: numbers.from_number,
            default_recipient_single_number: numbers.from_number,
            default_outgoing_callerid: numbers.to_number,
            default_composition_mode: "comment",
        },
    }),
}))
registerMessageAction("infobip-whatsapp-reply", replyAction({
    title: _t("WhatsApp Reply"),
    icon: "oi_whatsapp",
    sequence: 121,
    channel: "WhatsApp",
    buildAction: (message, numbers) => ({
        name: _t("Send WhatsApp Message"),
        res_model: "connect.infobip.whatsapp_composer",
        context: {
            default_phone: numbers.from_number,
            infobip_reply_number: numbers.to_number,
        },
    }),
}))
