import test from "node:test"
import assert from "node:assert/strict"
import {readFileSync} from "node:fs"
import {runInNewContext} from "node:vm"

const source = readFileSync(new URL("../static/src/widgets/phone_field/phone_field.js", import.meta.url), "utf8")
    .replace(/^import .*$/gm, "")

function field(record, call) {
    let patched
    runInNewContext(source, {
        PhoneField: class {}, useService() {}, patch: (target, methods) => { patched = methods },
    })
    const actions = []
    // A prototype keeps the actionButtons getter from running here.
    const component = {
        __proto__: patched,
        props: {name: "phone", record},
        env: {model: {orm: {call}}},
        threecxAction: {doAction: (action) => { actions.push(action) }},
    }
    return {actions, component, patched, click: () => component._onClickCallButton({preventDefault() {}})}
}

test("click-to-call dials the edited number of the record that owns the field", async () => {
    const record = {resModel: "res.partner", resId: 9, data: {phone: "101"}}
    record.model = {
        config: {resModel: "res.partner", resId: 1},
        mutex: {getUnlockedDef: async () => { record.data.phone = "102" }},
    }
    const calls = []
    const {actions, click} = field(record, async (model, method, args) => {
        calls.push(args)
        return {type: "ir.actions.act_url"}
    })
    await click()
    assert.equal(JSON.stringify(calls), '[["102","res.partner",9]]')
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

test("an Asterisk web phone keeps its own call button", async () => {
    let calls = 0, asterisk = 0
    const record = {data: {phone: "101"}, model: {mutex: {getUnlockedDef: async () => {}}}}
    const {component, patched, click} = field(record, () => { calls++ })
    // The handler of a patch that was loaded earlier.
    Object.setPrototypeOf(patched, {_onClickCallButton() { asterisk++ }})
    component.env.services = {connect_asterisk_phone: {}}
    await click()
    assert.deepEqual([asterisk, calls], [1, 0])
    // The service has no value for users of another provider.
    component.env.services.connect_asterisk_phone = null
    await click()
    assert.deepEqual([asterisk, calls], [1, 1])
})
