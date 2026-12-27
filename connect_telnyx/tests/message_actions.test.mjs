import test from "node:test"
import assert from "node:assert/strict"
import {readFileSync} from "node:fs"
import {runInNewContext} from "node:vm"

const source = readFileSync(new URL("../static/src/services/mail/message_actions.js", import.meta.url), "utf8")
function loadActions(session) {
    const actions = new Map()
    const registry = {category: () => ({
        add(name, action) {
            actions.set(name, action)
            return this
        },
    })}
    runInNewContext(source.replace(/^import .*$/gm, "").replace("export const", "const"),
        {registry, session, _t: text => text})
    return actions
}
const actions = loadActions({connect_telnyx_shortcuts: {call: true, whatsapp: true}})

test("Telnyx chat replies pass the original chatter ID, SMS still uses the phone number", async () => {
    const numbers = {from_number: "+12025550144", to_number: "+12025550145"}
    const orm = {call: async (model, method, ids) => {
        assert.equal(model, "mail.message")
        assert.equal(method, "get_message_numbers")
        assert.equal(ids[0], 91)
        return numbers
    }}
    const message = {id: 91, model: "res.partner", res_id: 38, message_type: "sms", telnyx_can_reply: true}
    for (const channel of ["sms", "whatsapp", "rcs"]) {
        let context
        const action = {doAction: options => { context = options.context }}
        await actions.get(`telnyx-${channel}-reply`).onClick({props: {message}, env: {services: {orm, action}}})
        assert.equal(context.default_res_id, 38)
        if (channel === "sms") {
            assert.equal(context.default_outgoing_callerid, numbers.to_number)
            assert.equal(context.telnyx_reply_mail_id, undefined)
        } else {
            assert.equal(context.default_phone, numbers.from_number)
            assert.equal(context.telnyx_reply_mail_id, message.id)
        }
    }
})

test("replying to an RCS via SMS never selects the RCS agent as caller ID", async () => {
    const message = {id: 91, model: "res.partner", res_id: 38, message_type: "RCS", telnyx_can_reply: true}
    const numbers = {from_number: "+12025550144", to_number: "service@rbm.goog"}
    let opened
    const services = {
        orm: {call: async () => numbers},
        action: {doAction(options) { opened = options }},
    }
    await actions.get("telnyx-sms-reply").onSelected({message, owner: {env: {services}}})
    assert.equal(opened.res_model, "sms.composer")
    assert.equal(opened.context.default_recipient_single_number_itf, numbers.from_number)
    assert.equal(opened.context.default_recipient_single_number, numbers.from_number)
    assert.ok(!opened.context.default_outgoing_callerid)
})

test("staff without a Connect account see no reply commands on linked messages", () => {
    const message = {id: 91, message_type: "sms", telnyx_can_reply: true}
    for (const session of [{}, {connect_telnyx_shortcuts: {}}]) {
        const unavailable = loadActions(session)
        for (const channel of ["sms", "whatsapp", "rcs"]) {
            const name = `telnyx-${channel}-reply`
            assert.ok(!unavailable.get(name).condition({message}))
            assert.ok(actions.get(name).condition({message}))
        }
    }
})

test("SMS inheritance preserves the two native body positions when another provider changes visibility", () => {
    const arch = readFileSync(new URL("../wizard/sms_composer_views.xml", import.meta.url), "utf8")
    // Twilio addresses the two native widgets by position and extends their
    // invisible expressions. Both installation orders must remain possible.
    const patches = Array.from(arch.matchAll(/<xpath expr="([^"]+)" position="([^"]+)">([\s\S]*?)<\/xpath>/g))
    for (const index of [1, 2]) {
        const target = `(//field[@name='body'][@widget='sms_widget'])[${index}]`
        const hide = patches.find(([, path, position]) => path === target && position === "replace")
        assert.match(hide?.[3] || "", /attrs=.*'telnyx_uploads', '!=', \[\].*>\$0</)
    }
    const editors = patches.filter(([, , , content]) => content.includes('<field name="body"'))
    // The editor must be outside the wrappers that hide the native SMS widgets.
    assert.deepEqual(editors.map(([, path, position]) => [path, position]), [
        ["//field[@name='mass_keep_log']", "before"],
    ])
})

test("internal comments and unlinked SMS have no Telnyx reply commands", () => {
    for (const definition of actions.values()) {
        assert.equal(definition.condition({message: {message_type: "comment"}}), false)
        assert.equal(definition.condition({props: {message: {message_type: "comment"}}}), false)
        assert.equal(definition.condition({message: {message_type: "sms", telnyx_can_reply: false}}), false)
        assert.equal(definition.condition({message: {message_type: "sms", telnyx_can_reply: true}}), true)
    }
})

test("Odoo 16 message actions open replies on the source thread even in the inbox", async () => {
    for (const channel of ["sms", "whatsapp", "rcs"]) {
        let opened
        const services = {
            orm: {async call(_, method, [id]) {
                assert.equal(method, "get_message_numbers")
                assert.equal(id, 91)
                return {from_number: "+12025550144", to_number: "+12025550145"}
            }},
            action: {doAction(options) { opened = options }},
        }
        const definition = actions.get(`telnyx-${channel}-reply`)
        const message = {id: 91, thread: {model: "res.partner", id: 38}, message_type: channel, telnyx_can_reply: true}
        const params = {message, owner: {env: {services}}, action: {definition}, thread: {model: "mail.box", id: "inbox"}}
        assert.ok(definition.name)
        assert.ok(definition.condition(params))
        await definition.onSelected(params)
        if (channel === "whatsapp") assert.match(opened.name, /Telnyx/)
        assert.equal(opened.context.default_res_model, "res.partner")
        assert.equal(opened.context.default_res_id, 38)
        assert.equal(opened.context.default_phone ?? opened.context.default_recipient_single_number_itf, "+12025550144")
        if (channel !== "sms") assert.equal(opened.context.telnyx_reply_mail_id, 91)
    }
})

test("WhatsApp replies identify Telnyx in both the chatter menu and composer", () => {
    const reply = actions.get("telnyx-whatsapp-reply")
    assert.match(reply.name, /Telnyx/)
    assert.match(reply.title, /Telnyx/)
})

test("the notification patch only uses what Odoo 16 accepts for existing fields", () => {
    const source = readFileSync(
        new URL("../static/src/services/mail/notification_model_patch.js", import.meta.url), "utf8")
        .replace(/^import .*$/gm, "")
    let patch
    runInNewContext(source, {
        registerPatch: value => { patch = value },
        // @mail/model/model_field marks a declaration like this.
        attr: value => ({...value, fieldType: "attribute"}),
    })
    assert.equal(patch.name, "Notification")
    for (const [name, field] of Object.entries(patch.fields)) {
        assert.deepEqual(Object.keys(field), ["compute"], name)
    }
    const {iconClass, iconTitle} = patch.fields
    assert.equal(iconClass.compute.call({notification_type: "RCS"}), "fa fa-commenting-o")
    assert.equal(iconTitle.compute.call({notification_type: "WhatsApp", env: {_t: text => text}}), "WhatsApp")
    assert.equal(iconClass.compute.call({notification_type: "email", _super: () => "core"}), "core")
})

test("a refresh keeps the record reached with the pager", async () => {
    const source = readFileSync(new URL("../static/src/js/soft_reload.js", import.meta.url), "utf8")
        .replace(/^import .*$/gm, "")
    let refresh
    runInNewContext(source, {registry: {category: () => ({add: (name, action) => { refresh = action }})}})
    const restored = []
    const controller = {jsId: "controller_3", exportedState: {resId: 1}, getLocalState: () => ({resId: 2})}
    const action = {currentController: controller,
        restore: async jsId => { restored.push([jsId, controller.exportedState.resId]) }}
    await refresh({services: {action}})
    assert.deepEqual(restored, [["controller_3", 2]])
    action.currentController = null
    await refresh({services: {action}})
    assert.equal(restored.length, 1)
})
