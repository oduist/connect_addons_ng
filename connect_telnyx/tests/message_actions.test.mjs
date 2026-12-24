import test from "node:test"
import assert from "node:assert/strict"
import {readFileSync} from "node:fs"
import {runInNewContext} from "node:vm"

const actions = new Map()
const registry = {category: () => ({
    add(name, action) {
        actions.set(name, action)
        return this
    },
})}
const source = readFileSync(new URL("../static/src/services/mail/message_actions.js", import.meta.url), "utf8")
runInNewContext(source.replace(/^import .*$/gm, "").replace("export const", "const"), {registry, _t: text => text})

test("Telnyx chat replies pass the original chatter ID, SMS still uses the phone number", async () => {
    const numbers = {from_number: "+12025550144", to_number: "+12025550145"}
    const orm = {call: async (model, method, ids) => {
        assert.equal(model, "mail.message")
        assert.equal(method, "get_message_numbers")
        assert.equal(ids[0], 91)
        return numbers
    }}
    const message = {id: 91, model: "res.partner", res_id: 38, Model: {env: {services: {orm}}}}
    for (const channel of ["sms", "whatsapp", "rcs"]) {
        let context
        const action = {doAction: options => { context = options.context }}
        await actions.get(`telnyx-${channel}-reply`).onClick({message, action})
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
