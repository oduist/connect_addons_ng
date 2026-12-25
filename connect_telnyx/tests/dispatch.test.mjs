import test from "node:test"
import assert from "node:assert/strict"
import { availableAgent, keepSelections } from "../static/src/components/queues/dispatch_selection.js"

const row = {id: 42, index: 0, agents: [{id: 21}, {id: 22}]}

test("the select value resolves to a numeric ID from the offered roster only", () => {
    assert.equal(availableAgent(row, "22"), 22)
    for (const value of ["", "23", "022", "2.2e1", "22x"]) {
        assert.equal(availableAgent(row, value), undefined)
    }
})

test("refresh preserves a choice for the same attempt and available agent only", () => {
    const choice = {[row.id]: 22}
    assert.deepEqual(keepSelections([row], [{...row, wait: 12}], choice), choice)
    for (const next of [[], [{...row, index: 1}], [{...row, id: 43}], [{...row, agents: [{id: 21}]}]]) {
        assert.deepEqual(keepSelections([row], next, choice), {})
    }
})
