import test from "node:test"
import assert from "node:assert/strict"
import {readFileSync} from "node:fs"
import {EventEmitter} from "node:events"
import {runInNewContext} from "node:vm"

// Owl 3 prop types are declarations only here.
const optional = {optional: () => optional}
const t = {object: () => optional, boolean: () => optional, string: () => optional}

// Owl 3 refs are signals: calling one returns the element.
const inputRef = () => {
    const element = {value: "", focus() {}}
    return () => element
}

function load(path, result, extra = {}) {
    const source = readFileSync(new URL("../static/src/" + path, import.meta.url), "utf8")
        .replace(/^import .*$/gm, "").replace(/^export /gm, "")
    return runInNewContext(source + "\n" + result, {
        Component: class {}, t, useProps: () => ({}), ConnectBrand: {}, Calls: {}, Contacts: {}, Favorites: {},
        user: {userId: 7}, setFocus() {}, _t: (text) => text,
        console: {log() {}, warn() {}, error() {}},
        document: {getElementById: () => null, location: {pathname: "/odoo"}},
        setTimeout: () => 1, clearTimeout() {}, setInterval: () => 1, clearInterval() {}, ...extra,
    })
}

class FakeCall extends EventEmitter {
    log = []
    active = true
    emit(name, ...args) {
        if (name === "hangup") this.active = false
        return super.emit(name, ...args)
    }
    from() { return "+12025550101" }
    accept() { this.log.push("accept") }
    decline() { this.log.push("decline") }
    hangup() { this.log.push("hangup") }
    async mute(flag) { this.log.push(`mute ${flag}`) }
    async sendDTMF(key) { this.log.push(key) }
}

class FakeAgent extends EventEmitter {
    calls = []
    connect() {}
    disconnect() { this.emit("disconnected", {reason: "USER_DISCONNECT"}) }
    callApplication() {
        if (this.calls.at(-1)?.active) throw new Error("Call already in progress.")
        const call = new FakeCall()
        this.calls.push(call)
        return call
    }
}

function setup({orm = async () => ({}), extra = {}} = {}) {
    const agents = []
    const timers = []
    const builder = {
        setAudio() { return this }, setCustomData(data) { this.data = data; return this }, build() { return {} },
    }
    const InfobipRTC = {
        ApplicationCallOptions: {builder: () => builder},
        createInfobipRtc() { agents.push(new FakeAgent()); return agents.at(-1) },
    }
    const Phone = load("components/phone/phone/phone.js", "Phone", {
        window: {InfobipRTC},
        setTimeout: (callback, delay) => { timers.push({callback, delay}); return timers.length },
        ...extra,
    })
    const notices = []
    const phone = Object.assign(Object.create(Phone.prototype), {
        id: 1, session: null, sipSessions: [], callsConfigId: "cfg", token: "t",
        callStatus: {Failed: "failed"}, phoneInput: inputRef(),
        tabs: {phone: "phone"}, lastActiveTab: "phone",
        status: {accepted: "accepted", ended: "ended"},
        closingSession: null, lastTokenRefresh: 0, tokenRetryTimer: null, tokenRetryDelay: 15000,
        state: {isActive: true, isDisplay: true, isDisplayLastState: true, isSoundMute: true,
            inCall: false, inIncoming: false, callerId: {}, phoneNumber: ""},
        bc: {postMessage() {}}, bus: {trigger() {}}, orm: {call: orm},
        notify() {}, notification: {add: (text) => notices.push(text)},
        searchPartner: async function (number) { this.state.callerId = {phoneNumber: number} },
    })
    phone.initUserAgent()
    return {phone, agents, timers, notices, builder}
}

const flush = () => new Promise((resolve) => setImmediate(resolve))

test("Enter dials the whole number even before the search has run", () => {
    const {phone} = setup()
    const dialed = []
    phone.prepareCall = ({phone: number}) => dialed.push(number)
    phone.phoneInput().value = "+1 (202) 555-0144"
    phone._onKeyupPhoneNumber({key: "Enter"})
    assert.deepEqual(dialed, ["+12025550144"])
})

test("a typed name is not dialed", () => {
    const {phone, notices} = setup()
    phone.prepareCall = () => assert.fail("dialed a name")
    phone.phoneInput().value = "John"
    phone._onClickMakeCall()
    assert.equal(phone.phoneInput().value, "John")
    assert.equal(notices.length, 1)
})

test("every digit typed during a call is sent once", async () => {
    const {phone, agents} = setup()
    await phone.prepareCall({phone: "+12025550144"})
    for (const key of ["1", "2", "2", "Shift", "#"]) phone._onKeyupPhoneNumber({key})
    phone._searchPhoneNumber()
    assert.deepEqual(agents[0].calls[0].log, ["1", "2", "2", "#"])
})

test("the call timer runs for a number typed without a plus", async () => {
    let tick
    const {phone, agents} = setup({extra: {setInterval: (callback) => { tick = callback }}})
    await phone.prepareCall({phone: "12025550144"})
    agents[0].calls[0].emit("established", {})
    tick()
    assert.equal(phone.state.callDurationTime, "00:00:01")
})

test("a failed mute does not show a muted microphone", async () => {
    const {phone, agents, notices} = setup()
    await phone.prepareCall({phone: "101"})
    const call = agents[0].calls[0]
    call.mute = async () => { throw new Error("reconnecting") }
    await phone._onClickMicrophoneMute()
    assert.ok(!phone.state.isMicrophoneMute)
    assert.equal(notices.length, 1)
    delete call.mute
    await phone._onClickMicrophoneMute()
    assert.equal(phone.state.isMicrophoneMute, true)
})

test("late events from a finished call leave the next call alone", async () => {
    const {phone, agents} = setup()
    await phone.prepareCall({phone: "101"})
    await phone._onClickEndCall()
    // The SDK refuses a second call until it confirms the hangup.
    const redial = phone.prepareCall({phone: "102"})
    await flush()
    assert.equal(agents[0].calls.length, 1)
    agents[0].calls[0].emit("hangup", {errorCode: {name: "NO_ERROR"}})
    await redial
    const [first, second] = agents[0].calls
    assert.deepEqual(first.log, ["hangup"])
    assert.equal(phone.state.inCall, true)
    assert.equal(phone.session.call, second)
})

test("a refused call shows its reason and a normal hangup does not", async () => {
    const {phone, agents, notices} = setup()
    await phone.prepareCall({phone: "101"})
    agents[0].calls[0].emit("hangup", {errorCode: {name: "DEVICE_FORBIDDEN", description: "No microphone"}})
    await flush()
    assert.deepEqual(notices, ["No microphone"])
    assert.equal(phone.state.inCall, false)
    await phone.prepareCall({phone: "101"})
    agents[0].calls[1].emit("established", {})
    agents[0].calls[1].emit("hangup", {errorCode: {name: "NORMAL_HANGUP", description: "Ended"}})
    await flush()
    assert.equal(notices.length, 1)
    assert.equal(phone.session, null)
})

test("hanging up while a redial waits cancels it", async () => {
    const {phone, agents, notices} = setup()
    await phone.prepareCall({phone: "101"})
    await phone._onClickEndCall()
    const redial = phone.prepareCall({phone: "102"})
    await flush()
    await phone._onClickEndCall()
    agents[0].calls[0].emit("hangup", {errorCode: {name: "NO_ERROR"}})
    await redial
    assert.equal(agents[0].calls.length, 1)
    assert.equal(phone.state.inCall, false)
    assert.deepEqual(notices, [])
})

test("an SDK error that does not end the call keeps it on screen", async () => {
    const {phone, agents} = setup()
    await phone.prepareCall({phone: "101"})
    agents[0].calls[0].emit("established", {})
    agents[0].calls[0].emit("error", {errorCode: {name: "MEDIA_ERROR"}})
    await flush()
    assert.equal(phone.state.inCall, true)
    assert.equal(phone.session.call, agents[0].calls[0])
})

test("an incoming call explains a failed answer, not a missed call", async () => {
    const {phone, notices} = setup()
    const missed = new FakeCall()
    await phone._handleIncoming(missed, {From: "12025550101"})
    missed.emit("hangup", {errorCode: {name: "NO_ANSWER", description: "Not answered"}})
    await flush()
    assert.deepEqual(notices, [])
    const blocked = new FakeCall()
    await phone._handleIncoming(blocked, {From: "12025550101"})
    phone._onClickAcceptIncoming()
    blocked.emit("hangup", {errorCode: {name: "DEVICE_FORBIDDEN", description: "No microphone"}})
    await flush()
    assert.deepEqual(notices, ["No microphone"])
    assert.equal(phone.session, null)
})

test("the systray button declines a call that is still ringing", async () => {
    const {phone} = setup()
    const call = new FakeCall()
    await phone._handleIncoming(call, {From: "12025550101"})
    assert.equal(phone.state.inIncoming, true)
    await phone._onClickEndCall()
    assert.deepEqual(call.log, ["decline"])
    assert.equal(phone.session, null)
})

test("a failed REST dial shows the server reason and frees the keypad", async () => {
    const {phone, notices} = setup({orm: async () => {
        throw Object.assign(new Error("Odoo Server Error"), {data: {message: "No outgoing caller ID"}})
    }})
    phone.viaRest = true
    await phone.prepareCall({phone: "101"})
    assert.deepEqual(notices, ["No outgoing caller ID"])
    assert.equal(phone.state.isDialingPanel, false)
})

test("a failed REST dial keeps a call that arrived meanwhile", async () => {
    let refuse
    const {phone, notices} = setup({orm: () => new Promise((resolve, reject) => { refuse = reject })})
    phone.viaRest = true
    const dial = phone.prepareCall({phone: "101"})
    await flush()
    const call = new FakeCall()
    await phone._handleIncoming(call, {From: "12025550101"})
    refuse(new Error("offline"))
    await dial
    assert.deepEqual(notices, ["offline"])
    assert.equal(phone.session.call, call)
    assert.equal(phone.state.inIncoming, true)
})

test("a formatted favorite is dialed without separators", async () => {
    const {phone, builder} = setup()
    await phone.prepareCall({phone: "+1 (202) 555-0144"})
    assert.equal(builder.data.dialed_number, "12025550144")
})

test("a number copied with invisible direction marks is dialed", async () => {
    const {phone, builder} = setup()
    phone.phoneInput().value = "\u202a+1 202 555 0144\u202c"
    phone._onClickMakeCall()
    await flush()
    assert.equal(builder.data.dialed_number, "12025550144")
})

test("a double click places one REST call", async () => {
    const requests = []
    const {phone} = setup({orm: (...args) => new Promise((resolve) => requests.push({args, resolve}))})
    phone.viaRest = true
    const dials = [phone.prepareCall({phone: "101"}), phone.prepareCall({phone: "101"})]
    await flush()
    dials.push(phone.prepareCall({phone: "101"}))
    await flush()
    assert.equal(requests.length, 1)
    requests[0].resolve()
    await Promise.all(dials)
    const next = phone.prepareCall({phone: "101"})
    await flush()
    assert.equal(requests.length, 2)
    requests[1].resolve()
    await next
})

test("the trunk zero in parentheses is not dialed", async () => {
    const {phone, agents, builder} = setup()
    phone.phoneInput().value = "+44 (0)20 7946 0018"
    phone._onClickMakeCall()
    await flush()
    assert.equal(builder.data.dialed_number, "442079460018")
    for (const [number, dialed] of [
        ["0044 (0)20 7946 0018", "00442079460018"], ["+39 (0)6 6982 0000", "390669820000"], ["(020) 7946 0018", "02079460018"],
    ]) {
        agents[0].calls.at(-1).emit("hangup", {})
        await phone.prepareCall({phone: number})
        assert.equal(builder.data.dialed_number, dialed)
    }
})

test("a failed lookup of a dialed number keeps the caller who rang meanwhile", async () => {
    const {phone} = setup()
    const lookup = phone.searchPartner
    let refuse
    phone.searchPartner = () => new Promise((resolve, reject) => { refuse = reject })
    const dial = phone.prepareCall({phone: "101"})
    phone.searchPartner = lookup
    await phone._handleIncoming(new FakeCall(), {From: "12025550101", Partner: "9", CallerName: "Ann"})
    refuse(new Error("offline"))
    await dial
    assert.equal(phone.state.isPartner, true)
    assert.equal(phone.state.callerId.partnerId, 9)
})

test("a colleague opens as a contact", async () => {
    const {phone} = setup({orm: async (model) => model === "res.partner"
        ? {id: false} : {id: 3, name: "Ann", user: [8, "Ann"], partner_id: 21}})
    delete phone.searchPartner
    await phone.searchPartner("101")
    assert.equal(phone.state.isPartner, true)
    assert.equal(phone.state.callerId.partnerId, 21)
})

test("a contact created from an incoming call gets an international number", async () => {
    const {phone} = setup()
    const created = []
    phone.action = {doAction: ({context}) => created.push(context.default_phone)}
    // A typed number stays as typed: it can be a national one.
    phone.state.callerId = {phoneNumber: "2025550144"}
    phone._createPartner()
    await phone._handleIncoming(new FakeCall(), {From: "12025550101"})
    for (const phoneNumber of ["12025550101", "+12025550101", "0170555010", "101"]) {
        phone.state.callerId = {phoneNumber}
        phone._createPartner()
    }
    assert.deepEqual(created, ["2025550144", "+12025550101", "+12025550101", "0170555010", "101"])
})

test("turning the sound on during a ringing call starts the ringtone", async () => {
    let played = 0
    const {phone} = setup({extra: {
        localStorage: {setItem() {}},
        Audio: class { play() { played++; return Promise.resolve() } pause() {} },
    }})
    await phone._handleIncoming(new FakeCall(), {From: "12025550101"})
    assert.equal(played, 0)
    phone._onClickSoundMute()
    assert.equal(played, 1)
})

test("a lost connection is retried until a token arrives", async () => {
    let answer = {error: "offline"}
    const {phone, agents, timers} = setup({orm: async () => answer})
    agents[0].emit("disconnected", {})
    await flush()
    assert.equal(timers.length, 1)
    assert.equal(timers[0].delay, 15000)
    answer = {token: "new"}
    phone.lastTokenRefresh = 0
    timers[0].callback()
    await flush()
    assert.equal(agents.length, 2)
    // Replacing the client must not count as another lost connection.
    assert.equal(timers.length, 1)
})

test("the web client does not wait for the Infobip token", () => {
    const added = []
    const registry = {category: () => ({add: (name) => added.push(name)})}
    const service = load("js/main.js", "phoneService", {
        registry, EventBus: class {}, PhoneSysTray: {}, Phone: {},
    })
    assert.equal(service.start({}, {orm: {call: () => new Promise(() => {})}}), undefined)
})

test("notifications are shown once next to another provider", () => {
    for (const [installed, expected] of [[[], 2], [["connectActionService"], 0]]) {
        const subscribed = []
        const service = load("services/actions/actions.js", "pbxActionService", {
            owl: {markup: (text) => text}, routerBus: {},
            registry: {category: () => ({add() {}, contains: (name) => installed.includes(name)})},
        })
        service.start({}, {bus_service: {addChannel() {}, subscribe: (name) => subscribed.push(name)}})
        assert.equal(subscribed.length, expected)
    }
})

test("reply actions open a draft from the customer's number", async () => {
    const actions = {}
    load("services/mail/message_actions.js", "", {
        registerMessageAction: (name, value) => { actions[name] = value },
    })
    const opened = []
    const owner = {env: {services: {
        orm: {call: async () => ({from_number: "+12025550101", to_number: "+12025550199"})},
        action: {doAction: (action) => opened.push(action)},
    }}}
    const message = {id: 5, message_type: "WhatsApp", thread: {model: "res.partner", id: 9}}
    const params = {message, owner}
    const reply = actions["infobip-whatsapp-reply"]
    assert.equal(reply.condition(params), true)
    assert.equal(actions["infobip-sms-reply"].condition(params), false)
    await reply.onSelected(params)
    assert.equal(opened[0].context.default_res_id, 9)
    assert.equal(opened[0].context.default_phone, "+12025550101")
    assert.equal(opened[0].context.infobip_reply_number, "+12025550199")
    message.message_type = "comment"
    assert.equal(reply.condition(params), false)
})

test("a slower answer to an earlier search is dropped", async () => {
    const Contacts = load("components/phone/contacts/contacts.js", "Contacts")
    const pending = []
    const contacts = Object.assign(Object.create(Contacts.prototype), {
        contactSearch: "all", state: {partners: [], users: []},
        orm: {searchRead: () => new Promise((resolve) => pending.push(resolve)), call: async () => []},
    })
    contacts._contactSearchQuery({searchQuery: "Jo"})
    contacts._contactSearchQuery({searchQuery: "John"})
    pending[1]([{id: 2}])
    pending[0]([{id: 1}])
    await flush()
    assert.deepEqual(contacts.state.partners, [{id: 2}])
})

function phoneField(record, call, services = {}) {
    const base = {
        get actionButtons() { return [{name: "Call", icon: "phone", href: "tel:1"}] },
        get value() { return this.props.record.data[this.props.name] },
        _onClickCallButton() { this.asterisk = true },
    }
    let field
    load("widgets/phone_field/phone_field.js", "", {
        // As in Odoo, super resolves to the handler patched in before.
        PhoneField: class {}, patch: (target, values) => { field = Object.setPrototypeOf(values, base) },
    })
    field.props = {record, name: "phone"}
    field.action = {doAction: () => assert.fail("opened a composer")}
    field.infobipOrm = {call}
    field.env = {services}
    return field
}

test("the call button dials the edited number of the record that owns the field", async () => {
    const calls = []
    const record = {resModel: "res.partner", resId: 9, data: {phone: "+12025550101"}, save: async () => false}
    record.model = {
        config: {resModel: "res.partner", resId: 1},
        mutex: {getUnlockedDef: async () => { record.data.phone = "+12025550102" }},
    }
    const field = phoneField(record, async (...args) => { calls.push(args) })
    await Promise.all([field._onClickCallButton({preventDefault() {}}), field._onClickCallButton({preventDefault() {}})])
    assert.equal(calls.length, 1)
    assert.deepEqual(Array.from(calls[0][2]), ["+12025550102", "res.partner", 9])
    await field._onClickInfobipWhatsappMessageButton({preventDefault() {}})
})

test("the WhatsApp button is offered to Connect users outside its own composer", () => {
    const names = (field) => Array.from(field.actionButtons, (button) => button.name)
    const record = {resModel: "res.partner", data: {phone: "+12025550101"}}
    const field = phoneField(record, () => {})
    assert.deepEqual(names(field), ["Call"])
    assert.equal(field.actionButtons[0].href, undefined)
    field.infobipConnectUser = true
    assert.deepEqual(names(field), ["Call", "WhatsApp via Infobip"])
    record.resModel = "connect.infobip.whatsapp_composer"
    assert.deepEqual(names(field), ["Call"])
})

test("the message button is hidden inside every message composer", () => {
    const field = phoneField({resModel: "res.partner"}, () => {})
    field.infobipConnectUser = true
    assert.equal(field.infobipWhatsapp, true)
    for (const model of ["connect.infobip.whatsapp_composer", "connect.telnyx.whatsapp_composer", "connect.telnyx.rcs_composer"]) {
        field.props.record.resModel = model
        assert.equal(field.infobipWhatsapp, false)
    }
})

test("the Asterisk web phone keeps its own call button", async () => {
    const field = phoneField({}, () => assert.fail("called the server"), {connect_asterisk_phone: {}})
    await field._onClickCallButton({preventDefault() {}})
    assert.equal(field.asterisk, true)
})

test("the systray hang-up button has its styles", () => {
    const tray = (type) => readFileSync(
        new URL(`../static/src/components/phone/tray/tray.${type}`, import.meta.url), "utf8")
    const [, name] = tray("scss").match(/^\.([\w-]+) \{/)
    assert.match(tray("xml"), new RegExp(`<div [^>]*class="${name}"`))
})
