/** @odoo-module **/

// A direct assistant transfer can arrive on a second line. Keep the text
// local to this component and discard a delayed response after a switch.
export function briefingKey(line) {
    if (!line?.incoming || !line.accepted || line.ended) return null
    const reference = [...line.headers].find(([name]) => name.toLowerCase() === 'odoo-brief')?.[1]
    const session = line.call.telnyxIDs?.telnyxSessionId
    if (!/^[a-zA-Z0-9_-]{32}$/.test(reference || '') || !/^[a-zA-Z0-9_-]{8,100}$/.test(session || '')) {
        return null
    }
    return [reference, session]
}

export function closeBriefing(phone) {
    clearTimeout(phone.briefingTimer)
    phone.pendingBriefing = null
    phone.state.briefing = null
}

// A custom SIP header only enables the control. Odoo authorizes each read.
export function captionKey(line) {
    if (!line?.incoming || !line.accepted || line.ended || line.held ||
        typeof line.sid !== "string" || !line.sid || line.sid.length > 512) return null
    const hint = [...line.headers].find(([name]) => name.toLowerCase() === "connect-captions")
    return hint?.[1] === "1" ? line.sid : null
}

export async function showCaptions(phone) {
    const line = phone.session
    const sid = captionKey(line)
    if (!sid || phone.practice) return
    closeBriefing(phone)
    const token = {}
    phone.pendingBriefing = token
    phone.state.briefing = {live: true, loading: true, lines: []}
    const active = () => phone.session === line && sid === captionKey(line) &&
        phone.state.isDisplay && phone.state.isDialingPanel && !phone.state.isHeld
    async function refresh() {
        if (phone.pendingBriefing !== token) return
        if (!active()) return closeBriefing(phone)
        // Expire the display even if an interrupted RPC never returns.
        phone.briefingTimer = setTimeout(() => closeBriefing(phone), 8000)
        let lines
        try {
            lines = await phone.orm.call("connect.channel", "telnyx_live_captions", [sid])
        } catch {
            lines = false
        }
        if (phone.pendingBriefing !== token) return
        clearTimeout(phone.briefingTimer)
        if (!active()) return closeBriefing(phone)
        if (!Array.isArray(lines) || !lines.every(text => typeof text === "string")) {
            phone.state.briefing = {live: true, unavailable: true, lines: []}
            phone.briefingTimer = setTimeout(() => closeBriefing(phone), 4000)
            return
        }
        const latest = lines.slice(-12).reverse()
        const current = phone.state.briefing
        if (current.loading || current.lines.length !== latest.length ||
                latest.some((text, i) => text !== current.lines[i])) {
            phone.state.briefing = {live: true, lines: latest}
        }
        phone.briefingTimer = setTimeout(refresh, 2000)
    }
    await refresh()
}

export async function showBriefing(phone, sample) {
    const line = phone.session
    if (!line?.incoming || !line.accepted || line.ended) return
    const key = briefingKey(line)
    if (!key && !phone.practice) return
    closeBriefing(phone)
    const request = {}
    phone.pendingBriefing = request
    phone.state.briefing = {loading: true, lines: []}
    phone.briefingTimer = setTimeout(() => closeBriefing(phone), 90000)
    let lines
    try {
        lines = phone.practice ? sample : await phone.orm.call('connect.call', 'telnyx_read_briefing', key)
    } catch {
        lines = []
    }
    if (phone.pendingBriefing !== request) return
    if (line.ended || line !== phone.session || (!phone.practice &&
        briefingKey(line)?.join('.') !== key.join('.'))) {
        closeBriefing(phone)
        return
    }
    phone.state.briefing = {loading: false, lines: Array.isArray(lines) ? lines : []}
}
