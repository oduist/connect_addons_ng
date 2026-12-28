/** @odoo-module **/

import {subscribe, unsubscribe} from "@connect/services/active_calls/bus"
import { Component, onMounted, onWillDestroy, useEffect, useExternalListener, useRef, useState, useSubEnv } from "@odoo/owl"
import { registry } from "@web/core/registry"
import { _t } from "@web/core/l10n/translation"
import { useService } from "@web/core/utils/hooks"
import { Layout } from "@web/search/layout"
import { getDefaultConfig } from "@web/views/view"
import { SelectCreateDialog } from "@web/views/view_dialogs/select_create_dialog"
import { chatRequest, forgetConversation, mayReply, sameRoute, selectConversation } from "./session"

const CHANGED = "connect_telnyx.chat_assignment"

class AssignmentChanged extends Error {}

export class AssistantChats extends Component {
    static template = "connect_telnyx.AssistantChats"
    static components = { Layout }
    static props = {"*": true}
    // A reloaded client action has no name of its own.
    static displayName = _t("Assistant chats")

    setup() {
        // The layout of Odoo 16 takes its control panel from the configuration of a view.
        useSubEnv({config: {...getDefaultConfig(), ...this.env.config}})
        this.orm = useService("orm")
        this.router = useService("router")
        this.dialog = useService("dialog")
        const params = this.props.action.params || {}
        this.profile = params.profile
        this.operatorDomain = params.operatorDomain
        this.name = this.profile ? params.name : _t("My Chats")
        this.generation = 0
        this.state = useState({
            rows: [], chat: null, pending: false, loaded: false, stale: false,
            draft: "", error: "", notice: "", warning: false,
        })
        this.labels = {
            ai: _t("Assistant"), mine: _t("You"), other: _t("Another operator"),
            delegated: _t("Assigned operator"),
        }
        this.roles = {assistant: _t("Assistant"), user: _t("Customer"), operator: _t("Operator")}
        this.time = new Intl.DateTimeFormat(undefined, {hour: "2-digit", minute: "2-digit"})
        const thread = useRef("thread")
        useEffect(() => {
            if (thread.el) thread.el.scrollTop = thread.el.scrollHeight
        }, () => [this.state.chat?.messages])
        if (!this.profile) {
            const bus = useService("bus_service")
            const changed = ({id, removed}) => {
                if (removed) {
                    this.generation++
                    forgetConversation(this.state, id)
                }
                if (this.state.pending) this.refreshPending = true
                else this.refresh()
            }
            subscribe(bus, CHANGED, changed)
            onWillDestroy(() => unsubscribe(bus, CHANGED, changed))
            useExternalListener(document, "visibilitychange", () => {
                if (!document.hidden) this.checkAccess()
            })
        }
        onMounted(() => {
            // Odoo restores a reloaded client action from the URL hash only.
            if (this.profile) this.router.pushState({profile: this.profile})
            this.showName()
            this.refresh()
        })
    }

    showName() {
        // Before Odoo 18 a page opened by its tag has no name and shows as Unnamed.
        this.env?.config?.setDisplayName?.(this.name || _t("Assistant chats"))
    }

    get ready() {
        return mayReply(this.state)
    }

    async rpc(method, ...args) {
        const generation = this.generation
        const result = await this.orm.call(...chatRequest(this.profile, method, args))
        if (generation !== this.generation) throw new AssignmentChanged()
        return result
    }

    async checkAccess() {
        const ids = this.state.rows.map(row => row.id)
        if (!ids.length) return
        let current = []
        try {
            current = await this.orm.search("connect.telnyx.ai.chat", [["id", "in", ids]])
        } catch {
            // Clear previous customer details if local access cannot be verified.
        }
        for (const id of ids) {
            if (!current.includes(id)) {
                this.generation++
                forgetConversation(this.state, id)
            }
        }
    }

    chooseOperator() {
        const chat = this.state.chat
        if (!this.profile || !chat || this.state.pending || this.state.stale) return
        this.dialog.add(SelectCreateDialog, {
            title: _t("Assign chat to a Connect user"), resModel: "res.users",
            domain: this.operatorDomain, noCreate: true, multiSelect: false,
            onSelected: ([id]) => this.assign(chat, id),
        })
    }

    async assign(chat, userId) {
        if (!this.profile || this.state.chat !== chat || this.state.stale) return
        return this.run(async () => {
            await this.rpc("assign_assistant_chat", chat.id, chat.revision, userId, chat.assignee_id)
            await this.read(chat.id)
        })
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
            // Revocation already cleared the affected thread. Recheck the list
            // without discarding a draft in a different, still assigned chat.
            if (error instanceof AssignmentChanged) {
                this.refreshPending = true
                return
            }
            s.stale = true
            if (!this.profile) {
                selectConversation(s, null)
                s.rows = []
            }
            s.error = error.data?.name === "odoo.exceptions.UserError" && error.data.message ||
                _t("The chat could not be verified. Refresh before continuing.")
        } finally {
            s.pending = false
            if (this.refreshPending) {
                this.refreshPending = false
                this.refresh()
            }
        }
    }

    async refresh() {
        const s = this.state
        return this.run(async () => {
            if (this.profile && !this.operatorDomain) {
                // The URL keeps the profile ID, but not its name or operators.
                const {params} = await this.rpc("action_open_chats")
                this.name = params.name
                this.showName()
                this.operatorDomain = params.operatorDomain
            }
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
            s.notice = this.profile ? _t("If delivery is uncertain, check Messages before sending again.") :
                _t("If delivery is uncertain, ask a Connect administrator before sending again.")
            const result = await this.rpc("reply_assistant_chat", id, revision, s.draft.trim())
            s.draft = ""
            if (result.status === "sent") {
                s.warning = false
                s.notice = _t("Telnyx accepted the reply.")
            } else if (result.status === "history_unconfirmed") {
                s.notice = this.profile ? _t("Reply accepted. Check the history in Telnyx before returning this chat to AI.") :
                    _t("Reply accepted. Ask an administrator to verify the history before resuming AI.")
            } else {
                s.notice = this.profile ? _t("Delivery unconfirmed. Check the receipt in Messages before sending again.") :
                    _t("Delivery unconfirmed. Ask a Connect administrator to check the receipt.")
            }
            await this.read(id)
        })
    }
}

registry.category("actions").add("connect_telnyx.live_chats", AssistantChats)
