import test from "node:test"
import assert from "node:assert/strict"
import {readFileSync} from "node:fs"
import {EventEmitter} from "node:events"
import {runInNewContext} from "node:vm"
import {DIALABLE, dialNumber} from "../static/src/components/phone/phone/dial_number.js"

const source = (path) => readFileSync(
    new URL("../static/src/components/phone/" + path, import.meta.url), "utf8")
    .replace(/^import .*$/gm, "").replace(/^export /gm, "")

function load(path, name, extra = {}) {
    return runInNewContext(source(path) + "\n" + name, {
        // Odoo 15 components read OWL from the global scope.
        owl: {Component: class {}, hooks: {}}, loadAssets: async () => {}, ConnectBrand: {}, Recents: {}, Contacts: {}, Favorites: {},
        user: {userId: 7}, session: {}, DIALABLE, dialNumber,
        voiceDiagnostic: () => ({}), setFocus() {}, console: {log() {}, warn() {}, error() {}},
        setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {}, ...extra,
    })
}

class FakeCall extends EventEmitter {
    constructor(status = "pending", from = "+12025550101") {
        super()
        this.state = status
        this.customParameters = new Map([["From", from]])
        this.parameters = {}
        this.log = []
    }
    status() { return this.state }
    // Like the SDK, both are ignored in the wrong state.
    disconnect() {
        if (this.state === "pending" || this.state === "closed") return
        this.state = "closed"
        this.log.push("disconnect")
        this.emit("disconnect")
    }
    reject() {
        if (this.state !== "pending") return
        this.state = "closed"
        this.log.push("reject")
        this.emit("reject")
    }
}

function setup(extra) {
    const Phone = load("phone/phone.js", "Phone", extra)
    const sent = []
    const notices = []
    const phone = Object.assign(Object.create(Phone.prototype), {
        id: 1, session: null, pendingDial: null, sipSessions: [], props: {token_data: {}},
        callStatus: {Failed: "failed"}, phoneInput: {el: null}, tabs: {phone: "phone"}, lastActiveTab: "phone",
        status: {accepted: "accepted", ended: "ended"},
        state: {isActive: true, isDisplay: false, inCall: false, inIncoming: false, callerId: {}, phoneNumber: ""},
        bc: {postMessage() {}},
        bus: {trigger: (name, detail) => sent.push([name, detail])},
        notify() {},
        notification: {add: (text) => notices.push(text)},
        searchPartner: async function (number) { this.state.callerId = {phoneNumber: number} },
    })
    return {phone, sent, notices}
}

function withDevice(extra) {
    const device = new EventEmitter()
    Object.assign(device, {
        state: "registered", audio: {incoming() {}}, register: async () => {}, updateToken() {},
    })
    const env = setup({Twilio: {Device: function () { return device }}, ...extra})
    env.phone.initUserAgent()
    return {...env, device}
}

const flush = () => new Promise((resolve) => setImmediate(resolve))

test("numbers reach the router as a bare extension or E.164", () => {
    assert.equal(dialNumber("101"), "101")
    assert.equal(dialNumber("+1 (202) 555-0144"), "+12025550144")
    assert.equal(dialNumber("12025550144"), "+12025550144")
    assert.equal(dialNumber("00442079460000"), "+442079460000")
    assert.equal(dialNumber("*98"), "*98")
})

test("End pressed before the SDK returns the call drops that call", async () => {
    const {phone, device} = withDevice()
    const call = new FakeCall("connecting")
    let ready
    device.connect = () => new Promise((resolve) => { ready = resolve })
    const dialing = phone.makeCall({phone: "101"})
    await phone._onClickEndCall()
    ready(call)
    await dialing
    assert.deepEqual(call.log, ["disconnect"])
    assert.equal(phone.session, null)
})

test("a dial does not displace an incoming call whose caller is being looked up", async () => {
    const {phone, device} = withDevice()
    phone.searchPartner = () => new Promise(() => {})
    const call = new FakeCall()
    device.emit("incoming", call)
    assert.equal(phone.session, call)
    device.connect = () => assert.fail("must not dial")
    await phone.prepareCall({phone: "101"})
    assert.equal(phone.session, call)
})

test("a call cancelled before it is announced does not block the phone", async () => {
    const {phone, device} = withDevice()
    device.emit("incoming", new FakeCall("closed"))
    await flush()
    assert.equal(phone.session, null)
    assert.equal(phone.state.inIncoming, false)
    const next = new FakeCall()
    device.emit("incoming", next)
    await flush()
    assert.equal(phone.session, next)
    assert.equal(phone.state.inIncoming, true)
})

test("a rejected second call leaves the current one unmarked", async () => {
    const {phone, device} = withDevice()
    device.emit("incoming", new FakeCall())
    await flush()
    const second = new FakeCall("pending", "whatsapp:+12025550102")
    device.emit("incoming", second)
    assert.deepEqual(second.log, ["reject"])
    assert.equal(phone.state.isWhatsapp, false)
})

test("the tray declines a ringing call and learns when a call ends", async () => {
    const {phone, sent, device} = withDevice()
    const call = new FakeCall()
    device.emit("incoming", call)
    await flush()
    assert.equal(sent.at(-1)[1].inCall, true)
    await phone._busPhoneHangUp()
    await flush()
    assert.deepEqual(call.log, ["reject"])
    assert.equal(sent.at(-1)[0], "busTraySetState")
    assert.equal(sent.at(-1)[1].inCall, false)
    assert.equal(phone.session, null)
})

test("the call timer runs whatever form the number was dialled in", () => {
    let tick
    const {phone} = setup({setInterval: (fn) => { tick = fn; return 1 }})
    phone.state.callerId = {phoneNumber: "12025550144"}
    phone.createCallCounter()
    tick()
    assert.equal(phone.state.callDurationTime, "00:00:01")
})

test("a failed lookup does not prevent the call", async () => {
    const {phone} = setup()
    const dialled = []
    phone.searchPartner = async () => { throw new Error("offline") }
    phone.makeCall = (props) => dialled.push(props.phone)
    await phone.prepareCall({phone: "101"})
    assert.deepEqual(dialled, ["101"])
    assert.equal(phone.state.callerId.phoneNumber, "101")
})

test("token renewal is retried until Odoo answers", async () => {
    const timers = []
    const {phone} = setup({setTimeout: (fn) => timers.push(fn)})
    const tokens = []
    let online = false
    phone.userAgent = {updateToken: (token) => tokens.push(token)}
    phone.orm = {call: async () => {
        if (!online) throw new Error("offline")
        return {token: "fresh"}
    }}
    await phone.updateToken()
    assert.equal(timers.length, 1)
    online = true
    await timers[0]()
    assert.deepEqual(tokens, ["fresh"])
    assert.equal(timers.length, 1)
})

test("a transfer sends a routable number and shows why it was refused", async () => {
    const {phone, notices} = setup()
    const numbers = []
    phone.orm = {call: async (model, method, [payload]) => {
        numbers.push(payload.number)
        throw Object.assign(new Error("Odoo Server Error"), {data: {message: "Use the conference controls."}})
    }}
    await phone._busPhoneMakeForward("(202) 555-0144")
    await phone._busPhoneMakeForward("+1 (202) 555-0144")
    assert.equal(numbers[1], "+12025550144")
    assert.equal(notices[0], "Use the conference controls.")
})

test("recording state of an ended call is not applied to the next one", async () => {
    const {phone} = setup()
    phone.session = {parameters: {CallSid: "first"}}
    phone.state.phone_status = "accepted"
    phone.state.recordingState = "on"
    let answer
    phone.orm = {call: () => new Promise((resolve) => { answer = resolve })}
    const sync = phone.syncRecordingState()
    phone.session = {parameters: {CallSid: "second"}}
    answer({state: "paused", recording_ref: "old"})
    await sync
    assert.equal(phone.state.recordingState, "on")
})

test("Enter on a name search does not dial the letters", () => {
    const {phone, notices} = setup()
    phone.prepareCall = () => assert.fail("must not dial")
    phone.state.phoneNumber = "John Smith"
    phone._onClickMakeCall()
    assert.equal(notices.length, 1)
})

test("contact search drops late answers and never forwards to a typed name", async () => {
    const Contacts = load("contacts/contacts.js", "Contacts")
    const answers = {}
    const forwarded = []
    const contacts = Object.assign(Object.create(Contacts.prototype), {
        contactSearch: "all", isForward: true,
        state: {partners: [], users: [], searchQuery: ""},
        orm: {
            call: async () => [],
            searchRead: (model, domain) => new Promise((resolve) => { answers[domain[1][2]] = resolve }),
        },
        bus: {trigger: (name, number) => forwarded.push(number)},
        notification: {add() {}},
    })
    contacts._contactSearchQuery({searchQuery: "jo"})
    contacts._contactSearchQuery({searchQuery: "john"})
    answers["%john%"]([])
    answers["%jo%"]([{id: 1, phone: "+12025550199"}])
    await flush()
    assert.equal(contacts.state.partners.length, 0)
    contacts._contactCall()
    assert.deepEqual(forwarded, [])
    contacts.state.searchQuery = "102"
    contacts._contactCall()
    assert.deepEqual(forwarded, ["102"])
})
