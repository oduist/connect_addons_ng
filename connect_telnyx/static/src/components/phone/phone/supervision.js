/** @odoo-module **/

const MODEL = "connect.telnyx.supervision"

function coachHeaders(line) {
    return line.coachHeaders || [...line.headers].filter(([name]) => name.toLowerCase() === "connect-coach")
}

export function isCoachInvite(line) {
    return coachHeaders(line).length > 0
}

export function coachReference(line) {
    const hints = coachHeaders(line)
    const value = hints.length === 1 && hints[0][1]
    return typeof value === "string" && /^[a-zA-Z0-9_-]{32}$/.test(value) ? value : null
}

function present(phone, line, notice) {
    line.assistance = notice
    if (phone.session === line) phone.state.assistance = notice
}

function schedule(phone, line) {
    clearTimeout(line.noticeTimer)
    if (!line.ended && line.assistance) line.noticeTimer = setTimeout(() => checkSupervision(phone, line), 4000)
}

export async function checkSupervision(phone, line) {
    if (phone.practice || !line?.incoming || line.ended || line.answeringRequest) return
    const reference = coachReference(line)
    if (!reference && (isCoachInvite(line) || !line.accepted || !line.sid)) return
    const key = reference || line.sid
    const method = reference ? "supervisor_line" : "supervision_notice"
    const token = line.noticeRequest = {}
    clearTimeout(line.noticeTimer)
    try {
        const notice = await phone.orm.call(MODEL, method, [key])
        if (line.ended || token !== line.noticeRequest || (coachReference(line) || line.sid) !== key) return
        if (!notice && reference && line.assistance?.host) {
            // Only a previously verified supervisory leg can be closed by
            // this signal. The mere presence of a SIP hint is insufficient.
            phone._disconnect(line)
            return
        }
        present(phone, line, notice ? {...notice, host: Boolean(reference)} : null)
    } catch {
        if (line.ended || token !== line.noticeRequest) return
        if (line.assistance) present(phone, line, {...line.assistance, stale: true})
    }
    schedule(phone, line)
    return line.assistance
}

// Check again at pickup. The employee may have stopped supervision after
// the phone started ringing, even if the invitation is still on screen.
export async function answerWithApproval(phone, line, answer) {
    if (line.ended || line.accepted || line.checkingInvite || line.answeringRequest) return
    if (!isCoachInvite(line)) return answer()
    line.checkingInvite = true
    const previous = line.assistance
    let timer
    try {
        const notice = coachReference(line) && await Promise.race([
            checkSupervision(phone, line),
            new Promise(resolve => { timer = setTimeout(() => resolve(null), 5000) }),
        ])
        if (line.ended || line.accepted || line.answeringRequest) return
        if (notice?.host && notice === line.assistance && !notice.stale &&
            Number.isInteger(notice.id) && notice.id > 0 &&
            ["joining", "active", "unknown"].includes(notice.state) &&
            ["monitor", "whisper", "barge"].includes(notice.mode) &&
            (!previous || (notice.id === previous.id && notice.mode === previous.mode))) {
            return answer()
        }
        phone.supervisorAnswerUnavailable()
    } finally {
        clearTimeout(timer)
        line.checkingInvite = false
    }
}

export async function respondToSupervision(phone, action) {
    const line = phone.session
    const data = line?.assistance
    if (!data || line.ended || line.answeringRequest || !["allow", "decline", "stop"].includes(action)) return
    if (action !== "stop" && (data.host || data.state !== "asking" || !line.accepted ||
        !line.sid || data.stale || line.held || phone.state.switchPending)) return
    line.answeringRequest = true
    line.noticeRequest = null
    clearTimeout(line.noticeTimer)
    present(phone, line, {...data, busy: true})
    try {
        if (action === "stop") await phone.orm.call(MODEL, "stop_supervision", [data.id])
        else await phone.orm.call(MODEL, "answer_supervision", [data.id, line.sid, data.mode, action === "allow"])
    } catch {
        // Never repeat a decision that may already have reached the server.
        if (!line.ended) phone.supervisionUnconfirmed()
    } finally {
        line.answeringRequest = false
        if (!line.ended) {
            present(phone, line, {...data, stale: true, busy: false})
            await checkSupervision(phone, line)
        }
    }
}

export function forgetSupervision(phone, line) {
    clearTimeout(line.noticeTimer)
    line.noticeRequest = null
    const data = line.assistance
    line.assistance = null
    if (data && !phone.practice && data.state !== "ending") {
        phone.orm.call(MODEL, "stop_supervision", [data.id]).catch(() => {})
    }
}
