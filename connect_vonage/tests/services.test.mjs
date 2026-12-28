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
    runInNewContext(read("services/actions/actions.js"), {registry, owl: {}, user: {userId: 7}, routerBus: {}})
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

test("SMS Reply opens the composer through the Odoo 19 action parameters", async () => {
    const {definition, owner, actions} = smsReply({from_number: "+12025550144", to_number: "+12025550199"})
    const message = {id: 5, message_type: "sms", record_name: "Azure", thread: {model: "res.partner", id: 9}}
    const params = {action: {}, store: {}, owner, message, thread: {model: "mail.box", id: "inbox"}}
    assert.equal(definition.name, "SMS Reply")
    assert.equal(definition.condition(params), true)
    assert.equal(definition.condition({...params, message: {message_type: "comment"}}), false)
    await definition.onSelected(params)
    const {res_model, context} = actions[0]
    assert.equal(res_model, "sms.composer")
    assert.equal(context.default_res_model, "res.partner")
    assert.equal(context.default_res_id, 9)
    assert.equal(context.default_recipient_single_number, "+12025550144")
    assert.equal(context.default_vonage_callerid, "+12025550199")
})

test("SMS Reply opens the composer through the Odoo 18 component", async () => {
    const {definition, owner, actions} = smsReply({from_number: "+12025550144", to_number: "+12025550199"})
    // Odoo 18 calls condition(component) and onClick(component) only.
    const component = {
        env: owner.env,
        props: {
            message: {id: 5, message_type: "sms", thread: {model: "res.partner", id: 9}},
            thread: {model: "mail.box", id: "inbox"},
        },
    }
    assert.equal(definition.condition(component), true)
    assert.equal(definition.condition({...component, props: {message: {message_type: "comment"}}}), false)
    await definition.onClick(component)
    const {res_model, context} = actions[0]
    assert.equal(res_model, "sms.composer")
    assert.equal(context.default_res_model, "res.partner")
    assert.equal(context.default_res_id, 9)
    assert.equal(context.default_recipient_single_number, "+12025550144")
    assert.equal(context.default_vonage_callerid, "+12025550199")
})

test("SMS Reply explains a message without numbers", async () => {
    const {definition, owner, actions, notes} = smsReply(false)
    await definition.onSelected({owner, message: {id: 5, message_type: "sms"}})
    assert.equal(actions.length, 0)
    assert.equal(notes.length, 1)
})
