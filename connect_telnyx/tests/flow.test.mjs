import test from "node:test"
import assert from "node:assert/strict"
import {readFileSync} from "node:fs"
import {runInNewContext} from "node:vm"
import {arrange, connector, newNode, ports, removeNode} from "../static/src/components/flow/layout.js"
import {previewInputs, sampleKey} from "../static/src/components/flow/preview.js"

const sprintf = (text, ...values) => text.replace(/%s/g, () => values.shift())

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

test("long paths wrap without overlapping nodes", () => {
    for (const count of [46, 80]) {
        const nodes = Array.from({length: count}, (_, i) => ({
            id: String(i), type: !i ? "start" : i + 1 < count ? "sound" : "hangup",
            exits: i + 1 < count ? {next: String(i + 1)} : {},
        }))
        const positions = Object.values(arrange(nodes))
        for (const [i, [x, y]] of positions.entries()) {
            assert.ok(x >= 0 && x <= 11800 && y >= 0 && y <= 11800)
            for (const [a, b] of positions.slice(0, i)) {
                assert.ok(Math.abs(x - a) >= 190 || Math.abs(y - b) >= 89)
            }
        }
    }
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

test("preview preserves strings, zero and explicit No without filling missing answers", () => {
    const node = newNode("ai_gather", "intake")
    node.answers = [{name: "order", type: "string"}, {name: "items", type: "integer"},
        {name: "repair", type: "boolean"}, {name: "confirmed", type: "boolean"}]
    const before = JSON.stringify(node)
    const samples = Object.fromEntries(node.answers.map((field, i) =>
        [sampleKey(node, field), ["0047", "0", "false", ""][i]]))
    const form = {graph: [node], samples, inputs: {}, raw: {}}
    assert.deepEqual(JSON.parse(previewInputs(form).intake), {order: "0047", items: 0, repair: false})
    for (const invalid of ["3.5", "1e9", "9007199254740992"]) {
        samples[sampleKey(node, node.answers[1])] = invalid
        assert.equal(JSON.parse(previewInputs(form).intake).items, invalid)
    }
    assert.equal(JSON.stringify(node), before)
})

test("preview sends only current fields and the selected mode", () => {
    const node = newNode("ai_gather", "intake")
    const key = sampleKey(node, node.answers[0])
    const other = newNode("ai_gather", "more")
    const form = {graph: [node, other, ...graph()], samples: {[key]: "repair"}, raw: {},
        inputs: {intake: '{"reason":"sales"}', removed: "old", menu: "2"}}
    assert.deepEqual(previewInputs(form), {intake: '{"reason":"repair"}', more: '{}', menu: '2', queue: 'timeout'})
    form.raw.intake = true
    assert.equal(previewInputs(form).intake, form.inputs.intake)
    form.raw.intake = false
    node.answers[0].name = "purpose"
    assert.equal(previewInputs(form).intake, '{}')
})

function designer(globals = {}) {
    const source = readFileSync(new URL("../static/src/components/flow/designer.js", import.meta.url), "utf8")
    const Designer = runInNewContext(source.replace(/^import .*$/gm, "").replace("export class", "class") +
        "\nFlowDesigner", {owl: {Component: class {}, hooks: globals, tags: {xml: () => ""}}, _t: text => text, sprintf, registry: {category: () => ({add() {}})}, removeNode,
            SelectCreateDialog: {}, FormViewDialog: {}, ...globals})
    return Object.assign(Object.create(Designer.prototype), {
        state: {editable: true, selectedId: "menu", graph: graph(), labels: {}, layout: {}, serial: 0},
        undoStack: [], notify: {add() {}},
    })
}

test("removing a node is blocked until the pending save finishes", () => {
    const editor = designer()
    editor.state.pending = true
    editor.remove()
    assert.ok(editor.node("menu"))
    assert.equal(editor.undoStack.length, 0)
    editor.state.pending = false
    editor.remove()
    assert.equal(editor.node("menu"), undefined)
})

test("a resource chosen during undo is saved on the current node", async () => {
    const editor = designer()
    let finish, dialog
    editor.state.models = {menu: "sound"}
    editor.title = () => "Menu"
    editor.snapshot = () => ({})
    editor.orm = {read: () => new Promise(resolve => {finish = resolve})}
    editor.dialog = {add: (component, props) => {dialog = props}}
    editor.resource()
    const saving = dialog.onSelected([7])
    editor.state.graph = JSON.parse(JSON.stringify(editor.state.graph))
    finish([{display_name: "Welcome"}])
    await saving
    assert.equal(editor.node("menu").ref, 7)
    assert.equal(editor.state.labels.menu, "Welcome")
})

test("a failed version switch resets the selector to the displayed graph", async () => {
    const editor = designer()
    editor.state.history = true
    editor.state.selected = 1
    editor.rpc = async () => { throw Error("offline") }
    await editor.selectVersion({target: {value: "2"}})
    assert.equal(editor.state.selected, 1)
    assert.equal(editor.state.serial, 1)
    assert.equal(editor.state.pending, false)
})

test("a menu with several digits suggests a unique key for all twenty choices", () => {
    const editor = designer()
    Object.assign(editor.current, {digits: 2, choices: []})
    for (let i = 0; i < 20; i++) editor.addChoice()
    const keys = editor.current.choices.map(choice => choice.key)
    assert.equal(new Set(keys).size, 20)
    assert.ok(keys.every(key => /^[0-9]{2}$/.test(key)))
})

test("an answer name is applied only after editing, so its routing survives", () => {
    const xml = readFileSync(new URL("../static/src/components/flow/designer.xml", import.meta.url), "utf8")
    assert.match(xml, /t-on-change="e => this\.gatherAnswer\(a_index, 'name'/)
    const editor = designer({clearTimeout() {}, setTimeout() {}})
    const node = newNode("ai_gather", "intake")
    Object.assign(node, {match: node.answers[0].name, equals: "repair"})
    node.exits.matched = "queue"
    editor.state.graph.push(node)
    editor.state.selectedId = "intake"
    editor.gatherAnswer(0, "name", "purpose")
    assert.equal(editor.current.match, "purpose")
    assert.equal(editor.current.equals, "repair")
    assert.equal(editor.current.exits.matched, "queue")
})

for (const correction of ["remove", "rename"]) {
    test("correcting a duplicate IVR key preserves the original route: " + correction, () => {
        const editor = designer()
        editor.addChoice()
        editor.choice(1, "key", {value: "1"})
        if (correction === "remove") editor.removeChoice(1)
        else editor.choice(1, "key", {value: "3"})
        assert.equal(editor.current.exits["key:1"], "queue")
        assert.equal(editor.current.exits["key:3"], undefined)
    })
}

test("renaming a routed choice onto a different route cannot discard either destination", () => {
    const editor = designer()
    editor.addChoice()
    editor.current.exits["key:2"] = "mail"
    const input = {value: "2"}
    editor.choice(0, "key", input)
    assert.equal(editor.current.exits["key:1"], "queue")
    assert.equal(editor.current.exits["key:2"], "mail")
    assert.equal(input.value, "1")
    assert.equal(editor.current.choices[0].key, "1")
    input.value = "3"
    editor.choice(0, "key", input)
    assert.equal(editor.current.exits["key:3"], "queue")
    assert.equal(editor.current.exits["key:1"], undefined)
})

test("a reloaded designer still knows its call flow", () => {
    let mounted
    const saved = {}
    const open = params => {
        const editor = designer({
            useService: () => ({}), useRef: () => ({}), useState: state => state, useEffect() {}, useExternalListener() {},
            useSetupAction() {}, onWillStart() {}, onMounted: callback => { mounted = callback }, window: {},
        })
        editor.props = {action: {params}}
        editor.setup()
        editor.router = {pushState: state => Object.assign(saved, state)}
        mounted()
        return editor
    }
    open({flow_id: 12})
    assert.equal(open({action: "connect_telnyx.flow_designer", ...saved}).flowId, 12)
})
