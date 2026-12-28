import test from "node:test"
import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { runInNewContext } from "node:vm"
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

test("a reloaded waiting list still knows its queue", async () => {
    const source = readFileSync(new URL("../static/src/components/queues/dispatch.js", import.meta.url), "utf8")
    const hooks = {}, queues = [], titles = []
    const DispatchBoard = runInNewContext(source.replace(/^import .*$/gm, "").replace("export class", "class") +
        "\nDispatchBoard", {
        owl: {Component: class {}, hooks: {
            useState: state => state, onWillUnmount() {}, onWillStart: callback => { hooks.start = callback },
            onMounted: callback => { hooks.mounted = callback },
        }, tags: {xml: () => ""}}, registry: { category: () => ({ add() {} }) }, useState: state => state,
        useService: () => ({ call: async (model, method, args) => {
            queues.push(args[0][0])
            return { name: "Support", rows: [], interval: 5 }
        } }),
        onWillStart: callback => { hooks.start = callback }, onMounted: callback => { hooks.mounted = callback },
        onWillUnmount() {}, setInterval() {}, document: { addEventListener() {} }, duration() {},
        availableAgent, keepSelections, _t: text => text,
    })
    const open = async params => {
        const view = new DispatchBoard(), saved = {}
        view.env = { config: { setDisplayName: name => { titles.push(name) } } }
        view.props = { action: { params } }
        view.setup()
        view.router = {pushState: state => Object.assign(saved, state)}
        await hooks.start()
        hooks.mounted()
        return saved
    }
    const saved = await open({ queue_id: 9 })
    await open({ action: "connect_telnyx.dispatch_board", ...saved })
    assert.deepEqual(queues, [9, 9])
    assert.equal(DispatchBoard.displayName, "Waiting calls")
    assert.deepEqual(titles, ["Support", "Support"])
})
