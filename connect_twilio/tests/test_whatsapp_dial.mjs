import test from "node:test"
import assert from "node:assert/strict"
import { prepareWhatsappDial } from "../static/src/components/phone/phone/whatsapp_dial.js"

const phone = "+12025550180"
const params = { To: "whatsapp:" + phone, Called: "whatsapp:" + phone, ConnectWaSender: "+12025550181" }

test("dial the number displayed before the permission check, with the original sender", async () => {
    const state = { phoneNumber: "1 (202) 555-0180" }
    const orm = { call(model, method, args) {
        assert.equal(model, "connect.twilio.domain")
        assert.equal(method, "prepare_whatsapp_call")
        assert.deepEqual(args, [phone])
        return params
    } }
    assert.deepEqual(await prepareWhatsappDial(orm, state), { phone, whatsappParams: params })
})

test("accept the separators and prefix of an ordinary dial", async () => {
    for (const phoneNumber of ["+1.202.555.0180", "0012025550180"]) {
        const orm = { call(model, method, args) { assert.deepEqual(args, [phone]); return params } }
        assert.equal((await prepareWhatsappDial(orm, { phoneNumber })).phone, phone)
    }
})

test("discard a stale authorization or an incomplete destination", async () => {
    for (const change of [{ phoneNumber: "+12025550189" }, { inCall: true }]) {
        const state = { phoneNumber: phone }
        const orm = { call() { Object.assign(state, change); return params } }
        assert.equal(await prepareWhatsappDial(orm, state), null)
    }
    for (const response of [false, null, {}, { ...params, Called: phone }, { ...params, To: phone }]) {
        assert.equal(await prepareWhatsappDial({ call: () => response }, { phoneNumber: phone }), null)
    }
})

test("propagate permission denial without a dial target", async () => {
    const orm = { call() { throw new Error("Permission denied") } }
    await assert.rejects(prepareWhatsappDial(orm, { phoneNumber: phone }), /Permission denied/)
})
