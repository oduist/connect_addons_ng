/** @odoo-module **/

export function guestNumber(value) {
    const number = typeof value === "string" && value.replace(/[() .-]/g, "")
    return /^\+[1-9][0-9]{6,14}$/.test(number || "") ? number : null
}

export function forgetRoom(line) {
    if (!line?.room) return
    const room = line.room
    line.room = null
    clearTimeout(room.timer)
    room.close?.()
}

export async function watchRoom(phone, line) {
    const room = line.room
    if (!room || line.ended) return
    let stage
    try {
        stage = await phone.orm.call("connect.channel", "telnyx_consultation_status", [room.payload])
    } catch {
        stage = "checking"
    }
    if (line.ended || line.room !== room) return
    if (["connected", "failed", "ended", "canceled"].includes(stage)) {
        room.stage = stage
    } else if (Date.now() >= room.deadline) {
        room.stage = "uncertain"
    } else {
        room.timer = setTimeout(() => watchRoom(phone, line), 1500)
    }
    if (phone.session === line) phone.state.roomStage = room.stage
}

// Line state and room references stay in the media owner tab. Commands
// issued from a stale dialog must never reach the next conversation.
export async function runRoomCommand(phone, line, room, action, ...args) {
    if (!room || room !== line.room || line.ended || !line.accepted || line.held ||
        phone.session !== line || !["participants", "invite", "mute"].includes(action)) return null
    const result = await phone.orm.call("connect.channel", "telnyx_conference_" + action, [room.payload, ...args])
    if (room !== line.room || line.ended || phone.session !== line || line.held) return null
    return result
}
