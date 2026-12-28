import test from "node:test"
import assert from "node:assert/strict"
import {readFileSync} from "node:fs"
import {runInNewContext} from "node:vm"

const read = (path) => readFileSync(new URL(`../static/src/${path}`, import.meta.url), "utf8")
    .replace(/^import .*$/gm, "").replace(/^export /gm, "")

function registryWith(names = []) {
    const items = new Map(names.map((name) => [name, {}]))
    const category = {
        contains: (name) => items.has(name),
        add(name, value) { items.set(name, value); return category },
    }
    return {items, registry: {category: () => category}}
}

function subscriptions(installed) {
    const {items, registry} = registryWith(installed)
    runInNewContext(read("services/actions/actions.js"), {registry, owl: {}, session: {uid: 7}})
    const channels = []
    items.get("connectVonageActionService").start({}, {
        bus_service: {addChannel() {}, subscribe: (name) => channels.push(name)},
    })
    return channels
}

test("notifications are shown once with several providers installed", () => {
    assert.deepEqual(subscriptions([]), ["connect_notify", "reload_view"])
    // The Telnyx and Infobip adapters yield to this one.
    assert.deepEqual(subscriptions(["connectTelnyxActionService"]), ["connect_notify", "reload_view"])
    assert.deepEqual(subscriptions(["connectInfobipActionService"]), ["connect_notify", "reload_view"])
    assert.deepEqual(subscriptions(["connectActionService"]), [])
})

function smsReply(numbers) {
    const {items, registry} = registryWith()
    runInNewContext(read("services/mail/message_actions.js"), {registry, _t: (text) => text})
    const actions = [], notes = []
    const services = {
        orm: {call: async () => numbers},
        notification: {add: (text) => notes.push(text)},
        action: {doAction: (action) => actions.push(action)},
    }
    return {definition: items.get("vonage-sms-reply"), owner: {env: {services}}, actions, notes}
}

test("SMS Reply opens the composer through the Odoo 17 message component", async () => {
    const {definition, owner, actions} = smsReply({from_number: "+12025550144", to_number: "+12025550199"})
    const message = {id: 5, type: "sms", model: "res.partner", res_id: 9, originThread: {name: "Azure"}}
    const component = {...owner, message, props: {message}}
    assert.equal(definition.title, "SMS Reply")
    assert.equal(definition.condition(component), true)
    assert.equal(definition.condition({...component, message: {type: "comment"}}), false)
    await definition.onClick(component)
    const {res_model, context} = actions[0]
    assert.equal(res_model, "sms.composer")
    assert.equal(context.default_res_model, "res.partner")
    assert.equal(context.default_res_id, 9)
    assert.equal(context.default_number_field_name, "Azure")
    assert.equal(context.default_recipient_single_number, "+12025550144")
    assert.equal(context.default_vonage_callerid, "+12025550199")
})

test("SMS Reply explains a message without numbers", async () => {
    const {definition, owner, actions, notes} = smsReply(false)
    await definition.onClick({...owner, message: {id: 5, type: "sms"}})
    assert.equal(actions.length, 0)
    assert.equal(notes.length, 1)
})
