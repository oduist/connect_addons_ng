import test from "node:test"
import assert from "node:assert/strict"
import {EventEmitter} from "node:events"
import {readFileSync} from "node:fs"
import {runInNewContext} from "node:vm"

const read = (path) => readFileSync(new URL(`../static/src/${path}`, import.meta.url), "utf8")
    .replace(/^import .*$/gm, "").replace(/^export /gm, "").replace('"use strict"', "")
const phoneSource = `${read("js/utils.js")}\n${read("components/phone/phone/phone.js")}\n;({Phone, dialNumber})`
const contactsSource = `${read("components/phone/contacts/contacts.js")}\nContacts`
const settle = () => new Promise((resolve) => setImmediate(resolve))
const plain = (value) => JSON.parse(JSON.stringify(value))

// Owl 3 passes the props through useProps(). Prop types are declarations only.
class Component { setup() {} }
const optional = {optional: () => optional}
const t = {object: () => optional, boolean: () => optional, string: () => optional}

function setup() {
    const clients = [], timers = [], tray = [], notes = []
    let ticks = []
    class VonageClient extends EventEmitter {
        constructor() {
            super()
            clients.push(this)
            this.log = []
            this.fail = []
            for (const method of ["createSession", "deleteSession", "refreshSession", "answer", "reject",
                "hangup", "mute", "unmute", "sendDTMF"]) {
                this[method] = async (...args) => {
                    this.log.push([method, ...args])
                    if (this.fail.includes(method)) throw new Error(method)
                }
            }
            this.serverCall = (data) => new Promise((resolve, reject) => {
                this.log.push(["serverCall", plain(data)])
                this.connected = resolve
                this.refused = reject
            })
        }
    }
    const props = {
        bus: {trigger: (name, detail) => tray.push([name, detail])},
        token_data: {token: "t", ttl: 3600},
    }
    const {Phone, dialNumber} = runInNewContext(phoneSource, {
        Component, t, useProps: () => props, ConnectBrand: {}, Calls: {}, Favorites: {}, Contacts: {}, user: {userId: 7},
        proxy: (state) => state, signal: {ref: () => { const el = {value: "", focus() {}}; return () => el }},
        useService: () => ({}), onWillStart() {}, onMounted() {},
        BroadcastChannel: class { postMessage() {} },
        localStorage: {getItem: () => null, setItem() {}},
        Audio: class { play() { return Promise.resolve() } pause() {} },
        window: {vonageClientSDK: {VonageClient}},
        console: {log() {}, warn() {}, error() {}},
        setTimeout: (callback, delay) => timers.push([callback, delay]), clearTimeout() {},
        setInterval: (callback) => ticks.push(callback), clearInterval() { ticks = [] },
    })
    const phone = new Phone()
    phone.notify = () => {}
    phone.notification = {add: (text) => notes.push(text)}
    phone.orm = {call: async (model, method) => ({
        api_get_partner: {id: 5, name: "Azure"},
        vonage_get_client_token: {token: "t2", ttl: 3600},
    })[method]}
    phone.initUserAgent()
    // The panel leaves the call screen 100 ms after a call.
    const closeCallScreen = () => { phone.state.inCall = false }
    return {phone, dialNumber, clients, client: clients[0], timers, tray, notes, closeCallScreen,
        tick: () => ticks.forEach((callback) => callback())}
}

test("only numbers are dialled", () => {
    const {dialNumber} = setup()
    assert.equal(dialNumber("1 (202) 555-0144"), "+12025550144")
    assert.equal(dialNumber("0012025550144"), "+12025550144")
    assert.equal(dialNumber("101"), "101")
    assert.equal(dialNumber("020 7946 0958"), "02079460958")
    assert.equal(dialNumber("+49 30/123\u2011456"), "+4930123456")
    assert.equal(dialNumber("\u202a+1 202 555 0144\u202c"), "+12025550144")
    assert.equal(dialNumber("*98"), "*98")
    assert.equal(dialNumber("+"), "")
    assert.equal(dialNumber("+49 30 1234567 / +49 170 7654321"), "")
    assert.equal(dialNumber("030 1234567 / 0170 7654321"), "")
    assert.equal(dialNumber("bob"), "")
    assert.equal(dialNumber("client:bob"), "")
    assert.equal(dialNumber(undefined), "")
})

test("a late hangup of the previous call does not end the redial", async () => {
    const {phone, client, tray, closeCallScreen, tick} = setup()
    phone.prepareCall({phone: "1 202 555 0144"})
    await settle()
    assert.deepEqual(client.log.at(-1), ["serverCall", {to: "12025550144"}])
    client.connected("A")
    await settle()
    client.emit("legStatusUpdate", "A", "leg", "ANSWERED")
    assert.equal(phone.state.phone_status, "accepted")
    tick()
    assert.equal(phone.state.callDurationTime, "00:00:01")

    client.fail = ["hangup"]
    await phone._onClickEndCall()
    assert.equal(phone.session, null)
    assert.equal(tray.at(-1)[0], "busTraySetState")
    assert.equal(tray.at(-1)[1].inCall, false)

    closeCallScreen()
    phone.prepareCall({phone: "101"})
    await settle()
    client.emit("callHangup", "A")
    await settle()
    client.connected("B")
    await settle()
    assert.equal(phone.session.callId, "B")
})

test("ending a call before the SDK returns its ID hangs it up", async () => {
    const {phone, client} = setup()
    phone.prepareCall({phone: "101"})
    await settle()
    await phone._onClickEndCall()
    client.connected("A")
    await settle()
    assert.equal(phone.session, null)
    assert.deepEqual(client.log.at(-1), ["hangup", "A"])
})

test("an incoming call does not take over a dial or a call", async () => {
    const {phone, client} = setup()
    phone.prepareCall({phone: "101"})
    await settle()
    client.emit("callInvite", "B", "123")
    assert.deepEqual(client.log.at(-1), ["reject", "B"])
    client.connected("A")
    await settle()
    client.emit("callInvite", "C", "123")
    assert.deepEqual(client.log.at(-1), ["reject", "C"])
    assert.equal(phone.session.callId, "A")
})

test("a failed dial tells the user and frees the phone", async () => {
    const {phone, client, notes} = setup()
    phone.orm.call = async () => { throw new Error("lookup") }
    phone.prepareCall({phone: "101"})
    await settle()
    client.refused(new Error("microphone"))
    await settle()
    assert.equal(notes.length, 1)
    assert.equal(phone.pendingDial, null)
    assert.equal(phone.session, null)
    phone.state.inCall = false
    phone.state.phoneNumber = "bob"
    phone._onClickMakeCall()
    assert.equal(notes.length, 2)
    assert.equal(phone.state.phoneNumber, "bob")
})

test("the tray rejects a ringing call and callers are matched in E.164", async () => {
    const {phone, client} = setup()
    client.emit("callInvite", "A", "12025550144")
    await settle()
    assert.equal(phone.state.callerId.phoneNumber, "+12025550144")
    assert.equal(phone.state.inIncoming, true)
    await phone._busPhoneHangUp()
    assert.deepEqual(client.log.at(-1), ["reject", "A"])
    assert.equal(phone.session, null)
    assert.equal(phone.state.inIncoming, false)
})

test("an invite canceled before the answer stops ringing", async () => {
    const {phone, client} = setup()
    client.emit("callInvite", "A", "101")
    await settle()
    client.emit("callInviteCancel", "A", "RemoteCancel")
    await settle()
    assert.equal(phone.session, null)
    assert.equal(phone.state.inIncoming, false)
})

test("a call ended while it is being answered is hung up", async () => {
    const {phone, client} = setup()
    let answered
    client.answer = () => new Promise((resolve) => { answered = resolve })
    client.emit("callInvite", "A", "101")
    await settle()
    phone._onClickAcceptIncoming()
    await phone._onClickEndCall()
    client.log.length = 0
    answered()
    await settle()
    assert.deepEqual(client.log, [["hangup", "A"]])
    assert.equal(phone.session, null)
})

test("a failed answer tells the user and frees the phone", async () => {
    const {phone, client, notes} = setup()
    client.fail = ["answer"]
    client.emit("callInvite", "A", "101")
    await settle()
    phone._onClickAcceptIncoming()
    await settle()
    assert.equal(notes.length, 1)
    assert.equal(phone.session, null)
    assert.equal(phone.state.phone_status, "ended")
})

test("the microphone is shown muted only when the SDK muted it", async () => {
    const {phone, client, notes} = setup()
    client.emit("callInvite", "A", "101")
    await settle()
    phone._onClickAcceptIncoming()
    await settle()
    client.fail = ["mute"]
    await phone._onClickMicrophoneMute()
    assert.equal(phone.state.isMicrophoneMute, false)
    assert.equal(notes.length, 1)
    client.fail = []
    await phone._onClickMicrophoneMute()
    assert.equal(phone.state.isMicrophoneMute, true)
})

test("typed tones follow the character, and none are sent without a call", async () => {
    const {phone, client} = setup()
    phone.sendDTMF("1")
    client.emit("callInvite", "A", "101")
    await settle()
    phone._onClickAcceptIncoming()
    await settle()
    client.log.length = 0
    phone._onInputPhoneNumber({data: "#"})
    phone._onInputPhoneNumber({data: null})
    assert.deepEqual(client.log, [["sendDTMF", "A", "#"]])
})

test("a pasted number can be dialled", () => {
    const {phone} = setup()
    phone.phoneInput().value = "+12025550144"
    phone._onInputPhoneNumber({data: null})
    assert.equal(phone.state.phoneNumber, "+12025550144")
})

test("a token refresh keeps a live call, and a lost session recovers", async () => {
    const {phone, clients, client, timers} = setup()
    await settle()
    client.emit("callInvite", "A", "101")
    await settle()
    client.fail = ["refreshSession"]
    await phone.updateToken()
    assert.equal(clients.length, 1)
    assert.equal(phone.session.callId, "A")
    assert.equal(timers.at(-1)[1], 30000)

    // Within ten seconds of the last request the next one is postponed.
    client.emit("sessionError", "TOKEN_EXPIRED")
    assert.ok(timers.at(-1)[1] <= 10000)
    phone.lastTokenRefresh = 0
    await phone.updateToken()
    assert.equal(clients.length, 2)
    assert.equal(phone.session, null)

    phone.orm.call = async () => { throw new Error("offline") }
    phone.lastTokenRefresh = 0
    await phone.updateToken()
    assert.equal(timers.at(-1)[1], 30000)
})

test("a session lost during a dial frees the phone", async () => {
    const {phone, clients, client, notes, closeCallScreen} = setup()
    phone.prepareCall({phone: "101"})
    await settle()
    client.fail = ["refreshSession"]
    phone.sessionLost = true
    await phone.updateToken()
    assert.equal(clients.length, 2)
    assert.equal(phone.pendingDial, null)
    assert.equal(notes.length, 1)
    closeCallScreen()
    client.connected("A")
    await settle()
    assert.equal(phone.session, null)
    assert.deepEqual(client.log.at(-1), ["hangup", "A"])
})

test("parallel token updates replace the session once", async () => {
    const {phone, clients, client} = setup()
    await settle()
    const refused = []
    client.refreshSession = () => new Promise((resolve, reject) => refused.push(reject))
    const updates = [phone.updateToken()]
    phone.lastTokenRefresh = 0
    updates.push(phone.updateToken())
    await settle()
    refused.forEach((reject) => reject(new Error("offline")))
    await Promise.all(updates)
    assert.equal(clients.length, 2)
})

test("a token error is retried, a disabled phone is not", async () => {
    const {phone, timers} = setup()
    await settle()
    const before = timers.length
    phone.orm.call = async () => ({token: false})
    await phone.updateToken()
    assert.equal(timers.length, before)
    phone.orm.call = async () => ({error: "database"})
    phone.lastTokenRefresh = 0
    await phone.updateToken()
    assert.equal(timers.at(-1)[1], 30000)
})

test("a double click on Call dials once without a warning", async () => {
    const {phone, client, notes} = setup()
    phone.state.phoneNumber = "101"
    phone._onClickMakeCall()
    phone._onClickMakeCall()
    await settle()
    assert.equal(notes.length, 0)
    assert.equal(client.log.filter(([name]) => name === "serverCall").length, 1)
    assert.equal(phone.state.callerId.partnerName, "Azure")
})

test("an incoming call rings before the caller lookup answers", async () => {
    const {phone, client} = setup()
    let found
    phone.orm.call = () => new Promise((resolve) => { found = resolve })
    client.emit("callInvite", "A", "12025550144")
    assert.equal(phone.state.inIncoming, true)
    found({id: 5, name: "Azure"})
    await settle()
    assert.equal(phone.state.callerId.partnerName, "Azure")
})

test("a slow contact search does not replace a newer one", async () => {
    const answers = {}
    const Contacts = runInNewContext(contactsSource, {
        Component, t, useProps: () => ({bus: {}}), setFocus() {}, proxy: (state) => state,
        signal: {ref: () => () => null}, onWillStart() {},
        useService: () => ({
            searchRead: (model, domain) => new Promise((resolve) => { answers[`partner ${domain[2][2]}`] = resolve }),
            call: (model, method, [query]) => new Promise((resolve) => { answers[`user ${query}`] = resolve }),
        }),
    })
    const contacts = new Contacts()
    contacts.setup()
    contacts._busContactSearchQuery({searchQuery: "a"})
    contacts._busContactSearchQuery({searchQuery: "az"})
    answers["partner %az%"]([{id: 2}])
    answers["user az"]([{id: 3}])
    await settle()
    answers["partner %a%"]([{id: 1}])
    answers["user a"]([{id: 1}])
    await settle()
    assert.deepEqual(plain(contacts.state.partners), [{id: 2}])
    assert.deepEqual(plain(contacts.state.users), [{id: 3}])
})

test("the tray hang-up button matches its styles", () => {
    const tray = (type) => readFileSync(
        new URL(`../static/src/components/phone/tray/tray.${type}`, import.meta.url), "utf8")
    const scope = tray("scss").match(/^\.([\w-]+) \{/)[1]
    assert.match(tray("xml"), new RegExp(`<div t-name="connect_vonage.menu"[^>]* class="${scope}"`))
})
