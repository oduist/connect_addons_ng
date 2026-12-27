/** @odoo-module **/

// A line owns each request and its timer. Neither can migrate to another call.
function identity(line) {
    if (line.incoming) return line.sid && {channel_sid: line.sid}
    return line.call.id && {rtc_id: line.call.id}
}

function present(phone, line, capture) {
    if (line.ended) return
    line.capture = capture
    if (phone.session === line) phone.state.capture = capture
    else phone._showLines()
}

export async function watchRecording(phone, line, attempt = 0) {
    if (phone.practice || line.ended || !line.accepted || line.captureBusy) return
    clearTimeout(line.captureTimer)
    const key = identity(line)
    const old = line.capture
    let result
    if (key) {
        try {
            result = await phone.orm.call("connect.channel", "get_softphone_recording_state",
                [{provider: "telnyx", ...key}])
        } catch { /* Retry only the status read. */ }
    }
    if (line.ended || line.capture !== old || line.captureBusy) return
    const known = result && result.state !== "unavailable"
    const requested = line.voiceRequested && !line.incoming
    const awaitingVoice = requested && attempt < 75 &&
        (result?.voice === "pending" || (!result?.voice && attempt < 5))
    if (requested && (!known || !result.voice || result.voice === "pending")) {
        const base = known ? result : old || {state: "unavailable", supported: false}
        result = {...base, voice: awaitingVoice ? "pending" : "missing"}
    }
    if (known || requested) present(phone, line, result)
    const transient = !known || ["automatic", "starting", "stopping"].includes(result.state) ||
        result.state === "off" && !result.supported
    const ringing = result?.state === "waiting" || !known && old?.state === "waiting"
    const recording = result?.state === "on" || !known && ["on", "error"].includes(old?.state)
    const automatic = result?.state === "automatic" || !known && old?.state === "automatic"
    // Odoo can still be waiting for Telnyx after the quick checks. Stopping here
    // would leave the line without a control for a running recording.
    const changing = ["starting", "stopping"].includes(result?.state)
    if (awaitingVoice || !known || attempt < 5 && transient || ringing || recording || automatic || changing) {
        line.captureTimer = setTimeout(() => watchRecording(phone, line, attempt + 1),
            awaitingVoice ? 2000 : ringing ? 1350 : attempt < 5 && transient ? 600 + 250 * attempt : 12000)
    }
}

export async function setRecording(phone, start) {
    const {session: line, state: s} = phone
    const capture = line?.capture
    if (phone.practice || !line?.accepted || line.ended || line.captureBusy || !capture?.supported ||
        capture.state !== (start ? "off" : "on") || !identity(line) || s.holdPending || s.handoff ||
        s.forwardPending || s.switchPending || start && (s.isHeld || line.held)) return
    clearTimeout(line.captureTimer)
    line.captureBusy = true
    present(phone, line, {...capture, state: start ? "starting" : "stopping"})
    const method = start ? "start_softphone_recording" : "stop_softphone_recording"
    try {
        const result = await phone.orm.call("connect.channel", method, [
            {provider: "telnyx", ...identity(line), revision: capture.revision},
        ])
        present(phone, line, result)
    } catch {
        present(phone, line, {...capture, state: "error"})
    } finally {
        line.captureBusy = false
        if (!line.ended && (["on", "error", "starting", "stopping"].includes(line.capture.state) || line.capture.voice === "pending")) {
            line.captureTimer = setTimeout(() => watchRecording(phone, line), 1500)
        }
    }
}
