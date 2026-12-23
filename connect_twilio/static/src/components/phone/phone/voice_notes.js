/** @odoo-module **/

// A closable, plain-text notice bound to this exact SDK Call. No cross-tab
// broadcast and no use of the HTML notification path in the general PBX bus.
export function listenForVoiceNotes(call, notification) {
    let closeNote = null
    let currentId = null
    let pending = null
    let timer = null
    let active = true

    function reset() {
        clearTimeout(timer)
        pending = null
        closeNote?.()
        closeNote = null
    }

    function onReceived(message) {
        if (!active || message?.messageType !== "user-defined-message" ||
            message.contentType !== "application/json") {
            return
        }
        let note = message.content
        if (typeof note === "string") {
            try {
                note = JSON.parse(note)
            } catch {
                return
            }
        }
        if (note?.type !== "connect.note" || !/^[a-f0-9]{32}$/.test(note.id) ||
            note.id === currentId || typeof note.text !== "string" ||
            !note.text.trim() || new TextEncoder().encode(note.text).length > 512) {
            return
        }
        reset()
        currentId = note.id
        const acknowledge = () => {
            if (!active || pending || currentId !== note.id) {
                return
            }
            try {
                pending = call.sendMessage({
                    messageType: "user-defined-message",
                    contentType: "application/json",
                    content: { type: "connect.note.ack", id: note.id },
                })
                timer = setTimeout(() => {
                    pending = null
                    notification.add("Acknowledgement unconfirmed. You can try again.", { type: "warning" })
                }, 8000)
            } catch {
                notification.add("Could not acknowledge this note.", { type: "warning" })
            }
        }
        closeNote = notification.add(note.text, {
            title: "Private call note", type: "info", sticky: true,
            buttons: [{ name: "Acknowledge", primary: true, onClick: acknowledge }],
        })
    }

    function onSent(message) {
        if (active && pending && message?.voiceEventSid === pending) {
            reset()
        }
    }

    call.on("messageReceived", onReceived)
    call.on("messageSent", onSent)
    return () => {
        active = false
        reset()
        call.removeListener("messageReceived", onReceived)
        call.removeListener("messageSent", onSent)
    }
}
