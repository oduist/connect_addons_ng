/** @odoo-module **/

export function historyRows(value, calls) {
    // Older versions saved a plain-text preview. Ask for a fresh search on upgrade.
    try {
        const {rows, more} = JSON.parse(value)
        if (!Array.isArray(rows) || rows.length > 50 || typeof more !== "boolean") {
            return null
        }
        const seen = new Set()
        const pattern = calls ? /^CA[a-fA-F0-9]{32}$/ : /^(?:SM|MM)[a-fA-F0-9]{32}$/
        for (const row of rows) {
            if (!pattern.test(row.sid) || seen.has(row.sid)) {
                return null
            }
            seen.add(row.sid)
            row.selectable = calls || (row.direction === "inbound" && row.status === "received")
        }
        return {rows, more}
    } catch {
        return null
    }
}

export function selectHistoryRow(record, calls, row) {
    if (row.selectable) {
        const field = calls ? "twilio_recover_sid" : "twilio_recover_message_sid"
        return record.update({ [field]: row.sid })
    }
}
