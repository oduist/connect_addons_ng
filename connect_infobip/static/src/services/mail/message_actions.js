/** @odoo-module */

import {_t} from "@web/core/l10n/translation"
import {registry} from "@web/core/registry"

export const messageActionsRegistry = registry.category("mail.message/actions")

function replyAction({title, icon, sequence, channel, buildAction}) {
    // Odoo 17 and 18 pass the component. Odoo 19 passes the action parameters,
    // calls onSelected and reads the label from name.
    const record = (params) => params.message ?? params.props?.message
    // Odoo 17 keeps message_type under the name type.
    const messageType = (message) => message?.message_type ?? message?.type

    async function reply(params) {
        const {orm, notification, action} = (params.owner ?? params).env.services
        const message = record(params)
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
        condition: (params) => messageType(record(params)) === channel,
        icon,
        sequence,
        title,
        name: title,
        onClick: reply,
        onSelected: reply,
    }
}

messageActionsRegistry
    .add("infobip-sms-reply", replyAction({
        title: _t("SMS Reply"),
        icon: "fa fa-mail-reply",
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
    .add("infobip-whatsapp-reply", replyAction({
        title: _t("WhatsApp Reply"),
        icon: "fa fa-whatsapp",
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
