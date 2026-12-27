/** @odoo-module **/

// An old SDK callback can update its line, never a different line's microphone.
export function syncHold(phone, session, held) {
    if (!session || session.ended) return
    if (phone.session !== session || !phone.state.inCall) {
        if (phone.lines?.lines.get(session.call.id) === session && session.accepted) {
            session.mute(true)
            session.setOutput(false)
            session.held = held
        }
        return
    }
    session.held = held
    phone.state.isHeld = held
    session.setOutput?.(!held)
    session.mute(held || phone.state.isMicrophoneMute)
}

export async function toggleHold(phone) {
    const {session, state} = phone
    if (!session?.accepted || session.ended || !state.inCall || state.holdPending) return false
    const call = session.call
    const resume = state.isHeld
    state.holdPending = true
    let timeout
    try {
        if (!resume) session.mute(true)
        const success = await Promise.race([
            resume ? call.unhold() : call.hold(),
            new Promise(resolve => { timeout = setTimeout(() => resolve(false), 8000) }),
        ])
        if (!success) throw new Error("Hold request failed")
        if (session !== phone.session || session.ended || session.call !== call) return false
        syncHold(phone, session, !resume)
        return true
    } catch (error) {
        if (phone.session === session && session.call === call && !session.ended && state.inCall) {
            syncHold(phone, session, session.call.state === "held")
            phone.notifyHoldError()
        }
        return false
    } finally {
        clearTimeout(timeout)
        if (phone.session === session) state.holdPending = false
    }
}

// Save the original line only after the SDK confirms hold. The waiting
// party or original caller can hang up at any point in this transition.
export async function withHeldLine(phone, proceed) {
    const {state, session} = phone
    if (!session?.accepted || session.ended || state.switchPending ||
        state.holdPending || state.forwardPending) return
    state.switchPending = true
    const alreadyHeld = state.isHeld
    try {
        if (!alreadyHeld && !await toggleHold(phone)) return
        if (phone.session !== session || session.ended || !state.isHeld) return
        await proceed()
    } finally {
        if (!alreadyHeld && session === phone.session && !session.ended && state.isHeld) {
            await toggleHold(phone)
        }
        state.switchPending = false
    }
}
