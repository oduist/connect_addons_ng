/** @odoo-module **/

// A refreshed conversation may keep its draft only for the same recipient
// and operator. Never cache conversation content in local or session storage.
export function sameRoute(first, second) {
    return Boolean(first && second && first.id && first.id === second.id &&
        first.channel === second.channel && first.sender === second.sender && first.customer === second.customer)
}

export function selectConversation(state, chat) {
    if (!sameRoute(state.chat, chat) || chat.receipt || chat.mode !== "mine" || state.chat.mode !== "mine") {
        state.draft = ""
    }
    state.chat = chat
    if (chat) {
        const row = state.rows.find((item) => item.id === chat.id)
        if (row) {
            Object.assign(row, {mode: chat.mode, updated: chat.updated, revision: chat.revision})
        }
    }
}

export function mayReply(state) {
    return Boolean(!state.pending && !state.stale && state.chat?.mode === "mine" &&
        !state.chat.receipt && state.chat.revision && state.draft.trim() && state.draft.length <= 1500)
}

// My Chats passes only the local grant ID. Profile methods expect a provider
// conversation ID and may be called only from the administrator's action.
export function chatRequest(profile, method, args) {
    if (profile) return ["connect.telnyx.ai.messaging", method, [[profile], ...args]]
    if (method === "list_assistant_chats") return ["connect.telnyx.ai.chat", method, []]
    const [id, ...rest] = args
    if (!Number.isSafeInteger(id) || id < 1) throw new Error("Missing assignment")
    return ["connect.telnyx.ai.chat", method, [[id], ...rest]]
}

export function forgetConversation(state, id) {
    state.rows = state.rows.filter(row => row.id !== id)
    if (state.chat?.id === id) {
        selectConversation(state, null)
        state.error = ""
        state.notice = ""
    }
}
