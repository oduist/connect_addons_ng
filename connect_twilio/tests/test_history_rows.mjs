import test from "node:test"
import assert from "node:assert/strict"
import {historyRows, selectHistoryRow} from "../static/src/services/actions/history_rows.js"

const sid = prefix => prefix + "7a".repeat(16)
const preview = (...rows) => JSON.stringify({rows, more: false})

test("Selecting a call edits the draft SID only", async () => {
    const page = historyRows(preview({sid: sid("CA")}), true)
    const changes = []
    await selectHistoryRow({update(values) { changes.push(values) }}, true, page.rows[0])
    assert.deepEqual(changes, [{twilio_recover_sid: sid("CA")}])
})

test("Only received inbound messages can fill the recovery form", async () => {
    const page = historyRows(preview(
        {sid: sid("MM"), direction: "inbound", status: "received"},
        {sid: sid("SM"), direction: "outbound-api", status: "delivered"},
        {sid: "SM" + "0".repeat(32), direction: "inbound", status: "receiving"},
    ), false)
    const changes = []
    const record = {update(values) { changes.push(values) }}
    for (const row of page.rows) {
        await selectHistoryRow(record, false, row)
    }
    assert.deepEqual(changes, [{twilio_recover_message_sid: sid("MM")}])
})

test("Reject cross-resource, duplicate and outdated preview rows", () => {
    const row = {sid: sid("CA")}
    assert.equal(historyRows(preview(row), false), null)
    assert.equal(historyRows(preview(row, row), true), null)
    assert.equal(historyRows("legacy text", true), null)
    assert.deepEqual(historyRows(preview(), false), {rows: [], more: false})
})
