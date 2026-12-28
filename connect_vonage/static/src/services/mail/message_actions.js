/** @odoo-module */

import {_t} from "@web/core/l10n/translation"
import {registry} from "@web/core/registry"

export const messageActionsRegistry = registry.category("mail.message/actions")

// On Odoo 16 the reply buttons of `connect` pass {message, env, action} and call
// `onClick`. Odoo 18 passes the component, Odoo 19 the action parameters, where
// `action` is the menu item, and calls `onSelected`.
function record(params) {
    return params.message ?? params.props?.message
}

async function reply(params) {
    const {orm, notification, action} = (params.owner ?? params).env.services
    const message = record(params)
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

messageActionsRegistry
    .add("vonage-sms-reply", {
        condition: (params) => record(params)?.message_type === "sms",
        icon: "fa fa-mail-reply",
        title: _t("SMS Reply"),
        name: _t("SMS Reply"),
        onClick: reply,
        onSelected: reply,
        sequence: 120,
    })
