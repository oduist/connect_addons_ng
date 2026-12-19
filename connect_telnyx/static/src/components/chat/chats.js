/** @odoo-module **/

import { Component, onMounted, useEffect, useRef, useState } from "@odoo/owl"
import { registry } from "@web/core/registry"
import { _t } from "@web/core/l10n/translation"
import { useService } from "@web/core/utils/hooks"
import { Layout } from "@web/search/layout"
import { mayReply, sameRoute, selectConversation } from "./session"

export class AssistantChats extends Component {
    static template = "connect_telnyx.AssistantChats"
    static components = { Layout }
    static props = {"*": true}

    setup() {
        this.orm = useService("orm")
        this.profile = this.props.action.params.profile
        this.name = this.props.action.params.name
        this.state = useState({
            rows: [], chat: null, pending: false, loaded: false, stale: false,
            draft: "", error: "", notice: "", warning: false,
        })
        this.labels = {ai: _t("Assistant"), mine: _t("You"), other: _t("Another operator")}
        this.roles = {assistant: _t("Assistant"), user: _t("Customer"), operator: _t("Operator")}
        this.time = new Intl.DateTimeFormat(undefined, {hour: "2-digit", minute: "2-digit"})
        const thread = useRef("thread")
        useEffect(() => {
            if (thread.el) thread.el.scrollTop = thread.el.scrollHeight
        }, () => [this.state.chat?.messages])
        onMounted(() => this.refresh())
    }

    get ready() {
        return mayReply(this.state)
    }

    rpc(method, ...args) {
        return this.orm.call("connect.telnyx.ai.messaging", method, [[this.profile], ...args])
    }

    async run(work) {
        const s = this.state
        if (s.pending) return
        s.pending = true
        s.error = ""
        s.notice = ""
        s.warning = false
        try {
            await work()
            s.stale = false
        } catch (error) {
            s.stale = true
            s.error = error.data?.name === "odoo.exceptions.UserError" && error.data.message ||
                _t("The chat could not be verified. Refresh before continuing.")
        } finally {
            s.pending = false
        }
    }

    async refresh() {
        const s = this.state
        return this.run(async () => {
            s.rows = await this.rpc("list_assistant_chats")
            s.loaded = true
            if (s.chat) {
                if (s.rows.some(row => sameRoute(row, s.chat))) {
                    await this.read(s.chat.id)
                } else {
                    selectConversation(s, null)
                    s.notice = _t("This conversation is no longer active.")
                }
            }
        })
    }

    async read(id) {
        const chat = await this.rpc("read_assistant_chat", id)
        if (!this.state.rows.some(row => sameRoute(row, chat))) {
            selectConversation(this.state, null)
            throw new Error("Chat address changed")
        }
        selectConversation(this.state, chat)
    }

    async open(row) {
        return this.run(async () => {
            if (!sameRoute(this.state.chat, row)) selectConversation(this.state, null)
            await this.read(row.id)
        })
    }

    back() {
        selectConversation(this.state, null)
        this.state.notice = ""
    }

    async mode(target) {
        const s = this.state
        if (s.stale || s.draft.trim() || !s.chat) return
        return this.run(async () => {
            const chat = s.chat
            const result = await this.rpc("set_assistant_chat_mode", chat.id, chat.revision, target)
            if (!sameRoute(chat, result) || result.mode !== target) throw new Error("Mode not confirmed")
            await this.read(chat.id)
        })
    }

    async send() {
        const s = this.state
        if (!this.ready) return
        return this.run(async () => {
            const {id, revision} = s.chat
            s.warning = true
            s.notice = _t("If delivery is uncertain, check Messages before sending again.")
            const result = await this.rpc("reply_assistant_chat", id, revision, s.draft.trim())
            s.draft = ""
            if (result.status === "sent") {
                s.warning = false
                s.notice = _t("Telnyx accepted the reply.")
            } else if (result.status === "history_unconfirmed") {
                s.notice = _t("Reply accepted. Check the history in Telnyx before returning this chat to AI.")
            } else {
                s.notice = _t("Delivery unconfirmed. Check the receipt in Messages before sending again.")
            }
            await this.read(id)
        })
    }
}

registry.category("actions").add("connect_telnyx.live_chats", AssistantChats)
