import test from "node:test"
import assert from "node:assert/strict"
import {change, duration, trend} from "../static/src/components/dashboard/metrics.js"

test("durations do not wrap at midnight or convert missing wait into zero", () => {
    assert.equal(duration(90062), "25:01:02")
    assert.equal(duration(null), "—")
    assert.equal(duration(0), "00:00")
})
test("period comparisons distinguish a new series and a zero change", () => {
    assert.equal(change(4, 0), null)
    assert.equal(change(0, 0), 0)
    assert.equal(change(2, 3), -33.3)
})
test("both time series use the same scale including a single local day", () => {
    const data = trend([{total:2}], [{total:8}], "total")
    assert.equal(data.now[0].x, 420)
    assert.equal(data.now[0].y, 120)
    assert.equal(data.before[0].y, 0)
    const many = Array.from({length:366}, () => ({total:0}))
    const span = trend(many, many, "total")
    assert.equal(span.dates.at(-1).index, 365)
    assert.ok(span.dates.length < 9)
    assert.equal(span.path.includes("NaN"), false)
})
