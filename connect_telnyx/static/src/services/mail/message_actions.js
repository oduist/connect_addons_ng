/** @odoo-module */

import {session} from "@web/session"
import {_t} from "@web/core/l10n/translation"
import {registry} from "@web/core/registry"

export const messageActionsRegistry = registry.category("mail.message/actions")

function replyAction(title, icon, sequence, model, name) {
    // Odoo 18 passes the component. Odoo 19 passes MessageAction.params,
    // where action is the menu item and thread may be the inbox.
    const record = params => params.message ?? params.props?.message
    async function reply(params) {
        const {orm, notification, action} = (params.owner ?? params).env.services
        const message = record(params)
        const id = message.id
        const context = {
            default_res_model: message.thread?.model ?? message.model,
            default_res_id: message.thread?.id ?? message.res_id,
        }
        const numbers = await orm.call("mail.message", "get_message_numbers", [id])
        if (!numbers) {
            notification.add(_t("You can't reply to this message!"), {type: "danger"})
            return
        }
        if (model === "sms.composer") {
            Object.assign(context, {
                default_number_field_name: message.record_name,
                default_recipient_single_number_itf: numbers.from_number,
                default_recipient_single_number: numbers.from_number,
                ...(message.message_type?.toLowerCase() === "rcs" ? {} : {default_outgoing_callerid: numbers.to_number}),
                default_composition_mode: "comment",
            })
        } else {
            Object.assign(context, {default_phone: numbers.from_number, telnyx_reply_mail_id: id})
        }
        return action.doAction({
            type: "ir.actions.act_window", target: "new", name, res_model: model,
            views: [[false, "form"]], context,
        })
    }
    return {
        condition: params => {
            const message = record(params)
            // Odoo 18 passes component props instead of the Odoo 19 store flag.
            if (!session.connect_telnyx_shortcuts?.whatsapp) return false
            return ["sms", "mms", "whatsapp", "rcs"].includes(message?.message_type?.toLowerCase()) &&
                (message.telnyx_can_reply ?? Boolean(params.props?.message))
        },
        icon, sequence, title, name: title, onClick: reply, onSelected: reply,
    }
}

messageActionsRegistry
    .add("telnyx-sms-reply", replyAction(
        _t("SMS Reply"), "fa fa-mail-reply", 120, "sms.composer", _t("Send Message")))
    .add("telnyx-whatsapp-reply", replyAction(
        _t("WhatsApp Reply via Telnyx"), "fa fa-whatsapp", 121, "connect.telnyx.whatsapp_composer", _t("Send WhatsApp Message via Telnyx")))
    .add("telnyx-rcs-reply", replyAction(
        _t("RCS Reply"), "fa fa-commenting-o", 122, "connect.telnyx.rcs_composer", _t("Send RCS Message")))
