/** @odoo-module **/

// Keep the raw ORM service for this request. A component-bound useService
// promise can stop resolving after unmount, leaving the late claim active.
export async function beginCheck(card, partner, doc, target, channel) {
    const { state, verificationOrm } = card
    if (card.closed || state.working || state.check) return
    state.working = true
    try {
        const check = await verificationOrm.call("connect.user", "telnyx_begin_verification",
            [partner, doc.key, target, true, channel])
        if (card.closed) {
            await verificationOrm.call("connect.user", "telnyx_cancel_verification", [check.reference])
            return
        }
        state.check = {...check, label: doc.label, method: card.channelNames[channel]}
        state.notice = ""
    } finally {
        if (!card.closed) state.working = false
    }
}
