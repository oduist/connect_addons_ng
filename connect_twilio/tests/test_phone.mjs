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

test("separators alone are not dialled as an empty number", async () => {
    const {phone, notices} = setup()
    const dialled = []
    phone.makeCall = (props) => dialled.push(props.phone)
    for (const typed of ["-", ".", "( )"]) await phone.prepareCall({phone: typed})
    assert.deepEqual(dialled, [])
    assert.equal(notices.length, 3)
    phone.state.phoneNumber = "-"
    phone._onClickMakeCall()
    assert.deepEqual(dialled, [])
    assert.match(notices.at(-1), /Enter a number to call/)
})

test("a phone without a published application explains why it cannot dial", async () => {
    const {phone, notices, device} = withDevice()
    device.connect = () => assert.fail("must not dial")
    phone.dialingUnavailable = true
    await phone.prepareCall({phone: "101"})
    assert.match(notices.at(-1), /Outgoing calls are not set up/)
    phone.state.phoneNumber = "+12025550144"
    phone._onClickMakeCall()
    phone.orm = {call: () => assert.fail("must not authorize")}
    await phone._onClickWhatsappCall()
    assert.equal(notices.length, 3)
    assert.equal(phone.state.phoneNumber, "+12025550144")
    phone.orm = {call: async () => ({token: "fresh", outgoing: true})}
    await phone.updateToken()
    let dialled
    device.connect = async ({params}) => { dialled = params.To; return new FakeCall("connecting") }
    await phone.prepareCall({phone: "101"})
    await flush()
    assert.equal(dialled, "101")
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

test("a recording click outranks a state read before it", async () => {
    const {phone} = setup()
    phone.session = {parameters: {CallSid: "live"}}
    phone.state.phone_status = "accepted"
    phone.state.recordingState = "on"
    let answer
    phone.orm = {call: (model, method) => method === "get_softphone_recording_state"
        ? new Promise((resolve) => { answer = resolve })
        : Promise.resolve({state: "off", recording_ref: "manual-off"})}
    const sync = phone.syncRecordingState()
    await phone._onClickRecordingToggle()
    answer({state: "on", recording_ref: "RE1"})
    await sync
    assert.equal(phone.state.recordingState, "off")
})

test("a failed stop is retried as a stop", async () => {
    const {phone} = setup()
    phone.session = {parameters: {CallSid: "live"}}
    phone.state.recordingState = "on"
    phone.state.recordingRef = "RE1"
    const actions = []
    phone.orm = {call: async (model, method) => {
        actions.push(method)
        throw Object.assign(new Error("Odoo Server Error"), {data: {message: "Check Twilio."}})
    }}
    await phone._onClickRecordingToggle()
    assert.equal(phone.state.recordingRef, "")
    assert.equal(phone.state.recordingError, "Check Twilio.")
    await phone._onClickRecordingToggle()
    assert.deepEqual(actions, ["stop_softphone_recording", "stop_softphone_recording"])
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

test("a finished transfer never ends the next call and is sent once", async () => {
    const {phone} = setup()
    let sent = 0
    let done
    phone.orm = {call: () => { sent++; return new Promise((resolve) => { done = resolve }) }}
    phone.session = new FakeCall("open")
    const transfer = phone._busPhoneMakeForward("102")
    await phone._busPhoneMakeForward("102")
    assert.equal(sent, 1)
    const next = new FakeCall("open")
    phone.session = next
    done({})
    await transfer
    assert.deepEqual(next.log, [])
    assert.equal(phone.forwarding, false)
})

test("a slow lookup for a dial does not rename an incoming caller", async () => {
    const {phone, device} = withDevice()
    delete phone.searchPartner
    const answers = {}
    phone.getPartner = (number) => new Promise((resolve) => { answers[number] = resolve })
    const dialing = phone.prepareCall({phone: "+12025550188"})
    device.emit("incoming", new FakeCall())
    answers["+12025550101"]({id: 1, name: "Caller"})
    await flush()
    answers["+12025550188"]({id: 2, name: "Dialled"})
    await dialing
    assert.equal(phone.state.callerId.partnerName, "Caller")
    assert.equal(phone.state.inIncoming, true)
})

test("the delayed reset of one call does not end the next on screen", async () => {
    const timers = new Map()
    let id = 0
    const {phone} = setup({
        setTimeout: (fn) => { timers.set(++id, fn); return id },
        clearTimeout: (timer) => timers.delete(timer),
    })
    await phone.endCall()
    phone.startCall()
    timers.forEach((fn) => fn())
    assert.equal(phone.state.inCall, true)
})

test("a refused microphone is explained to the user", () => {
    const {phone, notices} = setup()
    phone._onCallError({code: 31003})
    phone._onCallError({code: 31202})
    assert.equal(notices.length, 0)
    phone._onCallError({code: 31401})
    assert.equal(notices.length, 1)
})

test("a second contact clicked during the lookup does not rename the call", async () => {
    const {phone} = setup()
    delete phone.searchPartner
    const answers = {}
    const dialled = []
    phone.getPartner = (number) => new Promise((resolve) => { answers[number] = resolve })
    phone.makeCall = (props) => { dialled.push(props.phone); phone.state.inCall = true }
    const first = phone.prepareCall({phone: "+12025550101"})
    const second = phone.prepareCall({phone: "+12025550188"})
    answers["+12025550101"]({id: 1, name: "First"})
    await first
    answers["+12025550188"]({id: 2, name: "Second"})
    await second
    assert.deepEqual(dialled, ["+12025550101"])
    assert.equal(phone.state.callerId.phoneNumber, "+12025550101")
})

test("tones follow the typed character, stay in the field and wait for a session", () => {
    const {phone} = setup()
    phone.state.inCall = true
    phone.phoneInput.el = {value: "1"}
    phone._onInputPhoneNumber({data: "1"})
    assert.equal(phone.state.phoneNumber, "1")
    const tones = []
    phone.session = {sendDigits: (key) => tones.push(key)}
    phone.phoneInput.el.value = "1#"
    phone._onInputPhoneNumber({data: "#"})
    // Shift was released before the key.
    phone._onEnterPhoneNumber({key: "3"})
    phone._onInputPhoneNumber({data: null})
    assert.deepEqual(tones, ["#"])
    assert.equal(phone.state.phoneNumber, "1#")
})

test("Enter waits for both searches before taking a single match", async () => {
    const Contacts = load("contacts/contacts.js", "Contacts")
    const forwarded = []
    const notices = []
    let answer
    const contacts = Object.assign(Object.create(Contacts.prototype), {
        contactSearch: "all", isForward: true,
        state: {partners: [], users: [], searchQuery: ""},
        orm: {
            call: async () => [{id: 1, exten_number: "101"}],
            searchRead: () => new Promise((resolve) => { answer = resolve }),
        },
        bus: {trigger: (name, number) => forwarded.push(number)},
        notification: {add: (text) => notices.push(text)},
    })
    contacts._contactSearchQuery({searchQuery: "john"})
    await flush()
    contacts._contactCall()
    assert.deepEqual(forwarded, [])
    answer([])
    await flush()
    contacts._contactCall()
    assert.deepEqual(forwarded, ["101"])
    contacts.state.users = [{id: 1, exten_number: ""}]
    notices.length = 0
    contacts._contactCall()
    assert.deepEqual(forwarded, ["101"])
    assert.equal(notices.length, 1)
})

test("a call placed to your own group is outgoing", () => {
    const Recents = load("recents/recents.js", "Recents", {
        contactInitial: () => "", contactTone: () => "",
    })
    const recents = Object.assign(Object.create(Recents.prototype), {user: 7, favorites: []})
    const row = {id: 1, caller: "101", called: "600", create_date: "2026-01-01 10:00:00",
        caller_user: [7, "Me"], called_users: [7, "Me"], partner: false, status: "completed"}
    const own = recents._present(row)
    assert.deepEqual([own.isIncoming, own.name, own.number, own.userId], [false, "600", "600", false])
    const other = recents._present({...row, caller_user: [8, "Colleague"]})
    assert.deepEqual([other.isIncoming, other.name, other.number, other.userId], [true, "Colleague", "101", 8])
})
