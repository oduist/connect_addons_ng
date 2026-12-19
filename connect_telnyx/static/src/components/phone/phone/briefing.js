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
