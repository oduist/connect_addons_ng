import test from "node:test"
import assert from "node:assert/strict"
import {readFileSync} from "node:fs"
import {runInNewContext} from "node:vm"

const source = readFileSync(new URL("../static/src/widgets/phone_field/phone_field.js", import.meta.url), "utf8")
    .replace(/^import .*$/gm, "")

function field(record, call, {services = {}, inherited = {}} = {}) {
    let patched
    runInNewContext(source, {
        PhoneField: class {}, useService() {}, patch: (target, methods) => { patched = methods },
    })
    Object.setPrototypeOf(patched, inherited)
    const actions = []
    const component = Object.assign(Object.create(patched), {
        props: {name: "phone", record},
        env: {services, model: {orm: {call}}},
        action: {doAction: (action) => { actions.push(action) }},
    })
    return {actions, component, click: () => component._onClickCallButton({preventDefault() {}})}
}

test("click-to-call dials the edited number of the record that owns the field", async () => {
    const record = {resModel: "res.partner", resId: 9, data: {phone: "101"}}
    record.model = {
        config: {resModel: "res.partner", resId: 1},
        mutex: {getUnlockedDef: async () => { record.data.phone = "102" }},
    }
    const calls = []
    const {actions, click} = field(record, async (model, method, args) => {
        calls.push([model, method, ...args])
        return {type: "ir.actions.act_url"}
    })
    await click()
    assert.deepEqual(JSON.parse(JSON.stringify(calls)),
        [["connect.settings", "originate_call", "102", "res.partner", 9]])
    assert.equal(actions.length, 1)
})

test("a double click places one call", async () => {
    let calls = 0, release
    const record = {data: {phone: "101"}, model: {mutex: {getUnlockedDef: async () => {}}}}
    const {click} = field(record, () => {
        calls++
        return new Promise((resolve) => { release = resolve })
    })
    const first = click()
    await click()
    assert.equal(calls, 1)
    release(true)
    await first
    const again = click()
    await new Promise((resolve) => setImmediate(resolve))
    release(true)
    await again
    assert.equal(calls, 2)
})

test("the Asterisk web phone keeps its own click handler", async () => {
    let handled = 0
    const {click} = field({}, () => assert.fail("must not call the server"), {
        services: {connect_asterisk_phone: {}},
        inherited: {_onClickCallButton() { handled++ }},
    })
    await click()
    assert.equal(handled, 1)
})

test("the Call button of the Odoo phone field goes through Connect", async () => {
    const record = {resModel: "res.partner", resId: 9, data: {phone: "101"},
        model: {mutex: {getUnlockedDef: async () => {}}}}
    const calls = []
    const {component} = field(record, async (...args) => { calls.push(args) }, {
        inherited: {get actionButtons() { return [{href: "tel:101", icon: "phone", name: "Call"}] }},
    })
    const [button] = component.actionButtons
    assert.equal(button.href, undefined)
    assert.equal(button.icon, "phone")
    await button.onSelected({preventDefault() {}})
    assert.equal(calls.length, 1)
})
