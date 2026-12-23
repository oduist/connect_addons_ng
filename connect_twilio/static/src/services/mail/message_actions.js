/** @odoo-module */

import {_t} from "@web/core/l10n/translation"
import {registry} from "@web/core/registry"
import {session} from "@web/session"

export const messageActionsRegistry = registry.category("mail.message/actions")

messageActionsRegistry
    .add("sms-reply", {
        condition: (component) =>
            session.connect_twilio_shortcuts?.sms && component.message.message_type !== null && !["WhatsApp", "RCS"].includes(component.message.message_type),
        icon: "fa fa-mail-reply",
        title: _t("SMS Reply"),
        onClick: async (component) => {
            const orm = component.message.Model.env.services.orm
            const numbers = await orm.call("mail.message", 'get_message_numbers', [component.message.id])

            if (!numbers) {
                const notification = component.message.Model.env.services.notification
                notification.add(_t("You can't reply to this message."), {type: 'danger'})
                return
            }

            component.action.doAction(
                {
                    type: "ir.actions.act_window",
                    target: "new",
                    name: _t("Send Message"),
                    res_model: "sms.composer",
                    views: [[false, "form"]],
                    context: {
                        default_res_model: component.message.model,
                        default_res_id: component.message.res_id,
                        default_recipient_single_number_itf: numbers.from_number,
                        default_recipient_single_number: numbers.from_number,
                        default_outgoing_callerid: numbers.to_number,
                        default_composition_mode: "comment",
                    },
                },
            )
        },
        sequence: 120,
    })
    .add("twilio-rcs-reply", {
        condition: (component) => session.connect_twilio_shortcuts?.rich_messages && component.message.message_type === "RCS",
        icon: "fa fa-commenting-o",
        title: _t("Reply via RCS"),
        onClick: async (component) => {
            const orm = component.message.Model.env.services.orm
            const action = await orm.call("connect.message", "action_twilio_chatter_reply", [component.message.id])
            return component.action.doAction({...action, views: [[false, "form"]]})
        },
        sequence: 122,
    })
    .add("whatsapp-reply", {
        condition: (component) => session.connect_twilio_shortcuts?.rich_messages && component.message.message_type === "WhatsApp",
        icon: "fa fa-whatsapp",
        title: _t("WhatsApp Reply"),
        onClick: async (component) => {
            const orm = component.message.Model.env.services.orm
            const action = await orm.call("connect.message", "action_twilio_chatter_reply", [component.message.id])
            return component.action.doAction({...action, views: [[false, "form"]]})
        },
        sequence: 121,
    })
