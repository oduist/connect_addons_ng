import test from "node:test"
import assert from "node:assert/strict"
import {arrange, connector, newNode, ports, removeNode} from "../static/src/components/flow/layout.js"

function graph() {
    return [
        {...newNode("start", "start"), exits: {next: "schedule"}},
        {...newNode("schedule", "schedule"), exits: {open: "menu", closed: "mail"}},
        {...newNode("menu", "menu"), exits: {"key:1": "queue", invalid: "end", silence: "mail"}},
        {...newNode("queue", "queue"), exits: {timeout: "mail", overflow: "end"}},
        newNode("mailbox", "mail"), newNode("hangup", "end"),
    ]
}

test("place convergent exits after their latest predecessor", () => {
    const doc = graph()
    const before = JSON.stringify(doc)
    const coords = arrange(doc)
    for (const n of doc) {
        for (const target of Object.values(n.exits)) assert.ok(coords[target][0] > coords[n.id][0])
    }
    assert.notEqual(coords.mail[1], coords.end[1])
    assert.equal(JSON.stringify(doc), before)
})

test("incomplete drafts and cycles remain editable", () => {
    const doc = graph()
    doc[3].exits.timeout = "menu"
    doc[3].exits.overflow = "missing"
    const coords = arrange(doc)
    assert.equal(Object.keys(coords).length, doc.length)
    assert.doesNotMatch(connector(coords.queue, coords.menu, 0), /NaN|undefined/)
})

test("delete removes all incoming edges but protects Start", () => {
    const doc = graph()
    const updated = removeNode(doc, "mail")
    assert.equal(updated.length, doc.length - 1)
    assert.ok(updated.every(n => !Object.values(n.exits).includes("mail")))
    assert.deepEqual(removeNode(doc, "start"), doc)
    assert.equal(doc[2].exits.silence, "mail")
})

test("a read-only menu never needs the private list of choices", () => {
    assert.deepEqual(ports(newNode("menu", "test")), ["key:1", "invalid", "silence"])
    assert.deepEqual(ports({type:"menu",exits:{"choice 1":"n1",invalid:"n2",silence:"n3"}},true),
        ["choice 1","invalid","silence"])
})

test("long connections detour below cards along the path", () => {
    const path = connector([20, 50], [760, 50], 0, 340)
    assert.match(path, /,340 H/)
    assert.ok(path.endsWith("754,81"))
})

test("AI Gather keeps incomplete routing separate and retention off by default", () => {
    const node = newNode("ai_gather", "intake")
    assert.equal(node.retain, false)
    assert.deepEqual(ports(node), ["collected", "incomplete"])
    node.match = "reason"
    assert.deepEqual(ports(node), ["matched", "collected", "incomplete"])
    assert.deepEqual(ports({type:"ai_gather", exits:{matched:"n1",collected:"n2",incomplete:"n3"}}, true), ports(node))
})
