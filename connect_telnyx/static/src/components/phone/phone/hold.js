/** @odoo-module **/

// A delayed SDK reply must never change the microphone of another call.
export function syncHold(phone, session, held) {
    if (!session || phone.session !== session || session.ended || !phone.state.inCall) return
    phone.state.isHeld = held
    session.mute(held || phone.state.isMicrophoneMute)
}

export async function toggleHold(phone) {
    const {session, state} = phone
    if (!session?.accepted || session.ended || !state.inCall || state.holdPending) return
    const resume = state.isHeld
    state.holdPending = true
    let timeout
    try {
        if (!resume) session.mute(true)
        const success = await Promise.race([
            resume ? session.call.unhold() : session.call.hold(),
            new Promise(resolve => { timeout = setTimeout(() => resolve(false), 8000) }),
        ])
        if (!success) throw new Error("Hold request failed")
        syncHold(phone, session, !resume)
    } catch (error) {
        if (phone.session === session && !session.ended && state.inCall) {
            syncHold(phone, session, session.call.state === "held")
            phone.notifyHoldError()
        }
    } finally {
        clearTimeout(timeout)
        if (phone.session === session) state.holdPending = false
    }
}
