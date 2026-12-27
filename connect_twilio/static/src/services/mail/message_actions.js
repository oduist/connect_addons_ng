/** @odoo-module **/

import {_t} from "@web/core/l10n/translation"
import {registry} from "@web/core/registry"
import {session} from "@web/session"
import {replyAction} from "./reply_action"

export const messageActionsRegistry = registry.category("mail.message/actions")

messageActionsRegistry
    .add("sms-reply", replyAction({
        title: _t("SMS Reply"),
        channel: "sms",
        icon: "reply",
        sequence: 120,
        enabled: () => session.connect_twilio_shortcuts?.sms_reply,
    }))
    .add("twilio-rcs-reply", replyAction({
        title: _t("Reply via RCS"),
        channel: "RCS",
        icon: "mode_comment",
        sequence: 122,
        enabled: () => session.connect_twilio_shortcuts?.rich_messages,
    }))
    .add("whatsapp-reply", replyAction({
        title: _t("WhatsApp Reply"),
        channel: "WhatsApp",
        icon: "oi_whatsapp",
        sequence: 121,
        enabled: () => session.connect_twilio_shortcuts?.rich_messages,
    }))
