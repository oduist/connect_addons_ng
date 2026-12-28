import test from "node:test"
import assert from "node:assert/strict"
import {readFileSync} from "node:fs"
import {EventEmitter} from "node:events"
import {runInNewContext} from "node:vm"

const read = (path) => readFileSync(new URL("../static/src/" + path, import.meta.url), "utf8")
    .replace(/^import .*$/gm, "").replace(/^export /gm, "")

// Owl 3 prop types are declarations only here.
const optional = {optional: () => optional}
const t = {object: () => optional, boolean: () => optional, string: () => optional}

const flush = () => new Promise((resolve) => setImmediate(resolve))

/** Mount the real component against fake Odoo services and a fake JsSIP. */
async function mount({id = 1, partner = async () => ({id: false}), colleague = false, config = {}} = {}) {
    const agent = new EventEmitter()
    const env = {
        agent, sent: [], notices: [], dialled: [], lookups: [], timers: [], played: [],
        windowEvents: {}, registrations: 0,
    }
    Object.assign(agent, {
        start() {},
        register() { env.registrations++ },
        isConnected: () => true,
        isRegistered: () => phone.state.registered,
        call(target) {
            env.dialled.push(target)
            if (env.badTarget) throw new TypeError("Invalid target")
            return new Session("outgoing")
        },
    })
    const services = {
        orm: {
            async call(model, method, args) {
                if (method === "get_voicetel_sip_user_config") {
                    return {
                        user_config: {sip_user: "101", sip_password: "synthetic"},
                        phone_config: {phone_ring_volume: 100, call_popup_is_enabled: false, ...config},
                    }
                }
                if (method === "voicetel_get_phone_settings") {
                    return {user_agent: {
                        phone_sip_protocol: "wss", phone_sip_proxy: "tenant.example.com",
                        phone_websocket: "wss://tenant.example.com/ws", phone_realm: "tenant.example.com", phone_stun_server: "stun.example.com:3478",
                    }}
                }
                env.lookups.push([method, args[0]])
                return method === "api_get_partner" ? partner(args[0]) : colleague
            },
        },
        notification: {add: (message) => env.notices.push(message)},
        action: {doAction() {}},
    }
    const element = () => ({
        value: "", focus() {}, addEventListener() {}, setAttribute() {}, pause() { this.pauses = (this.pauses || 0) + 1 },
        play() { env.played.push(this); return Promise.resolve() },
    })
    const hooks = {start: null, mounted: null}
    env.bus = {trigger() {}, addEventListener() {}}
    const Phone = runInNewContext(read("js/utils.js") + read("components/phone/phone.js") + "\nPhone", {
        Component: class { setup() {} }, t, useProps: () => ({bus: env.bus}),
        Calls: {}, Favorites: {}, Contacts: {},
        user: {userId: 7}, _t: (text, ...args) => text.replace("%s", () => args.shift()),
        loadJS: async () => {}, markup: (text) => text,
        useService: (name) => services[name], proxy: (value) => value,
        signal: {ref: () => { const el = element(); return () => el }}, useDebounced: (callback) => callback,
        onWillStart: (callback) => { hooks.start = callback },
        onMounted: (callback) => { hooks.mounted = callback },
        Audio: function () { return element() },
        BroadcastChannel: class { constructor(name) { env.channel = name } postMessage(message) { env.sent.push(message) } },
        JsSIP: {
            WebSocketInterface: class {}, debug: {enable() {}, disable() {}},
            UA: function (configuration) { env.configuration = configuration; return agent },
        },
        document: {createElement: element, addEventListener() {}},
        window: {addEventListener: (name, callback) => { env.windowEvents[name] = callback }},
        navigator: {userAgent: "Chrome", mediaDevices: {getUserMedia() {}}, permissions: {query: async () => ({state: "granted"})}},
        localStorage: {getItem: () => null, setItem() {}},
        console: {log() {}, error() {}},
        setTimeout: (callback, delay) => env.timers.push({callback, delay}),
        clearTimeout: (id) => { if (id) env.timers[id - 1].callback = () => {} },
        setInterval: () => 0, clearInterval() {},
    })
    const phone = new Phone()
    phone.setup()
    phone.id = id
    phone.windows = [id]
    await hooks.start()
    hooks.mounted()
    agent.emit("registered")
    env.sent.length = 0
    env.receive = (event, params) => phone.bc.onmessage({data: {event, params}})
    env.incoming = async (headers = {}, number = "+12025550101") => {
        const session = new Session("incoming", number, headers)
        agent.emit("newRTCSession", {session})
        await flush()
        return session
    }
    return {phone, env}
}

class Session extends EventEmitter {
    constructor(direction, number, headers = {}) {
        super()
        this.direction = direction
        this.answers = 0
        this.ended = false
        this._request = {from: {_uri: {_user: number}}, headers}
    }
    answer(options) { this.answers++; this.options = options }
    isEnded() { return this.ended }
    refer(target, {eventHandlers}) { this.referred = target; this.referEvents = eventHandlers; return this }
    isInProgress() { return !this.answers && !this.ended }
    mute() { this.muted = true; this.track = this.isMicrophoneOpen ? "muted" : "missing" }
    unmute() { this.muted = false; this.track = "live" }
    isMuted() { return {audio: Boolean(this.muted)} }
    sendDTMF(tones) { this.tones = (this.tones || "") + tones }
    terminate({status_code} = {}) {
        this.ended = true
        this.code = status_code
        this.emit("failed", {cause: "Canceled"})
    }
}

test("closing an idle tab hands registration to the previous tab", async () => {
    const closing = await mount({id: 2})
    closing.env.windowEvents.pagehide({})
    assert.deepEqual(closing.env.sent.map((m) => [m.event, m.params.id]), [["bcCloseTab", 2]])

    const {env, phone} = await mount()
    env.receive("bcNewTab", {id: 2})
    env.receive("bcCloseTab", {id: 2})
    assert.equal(env.registrations, 1)
    await env.incoming()
    assert.ok(env.played.includes(phone.incomingPlayer), "the remaining tab rings")
})

test("closing an older tab hands over the registration it refreshed", async () => {
    const {env} = await mount({id: 2})
    env.receive("bcCloseTab", {id: 1})
    assert.equal(env.registrations, 1)
    env.receive("bcNewTab", {id: 3})
    env.receive("bcCloseTab", {id: 1})
    assert.equal(env.registrations, 1, "only the last tab takes the calls")
})

test("a registration lost to a server error is tried again", async () => {
    const {env} = await mount()
    const failed = (response) => {
        env.timers.length = 0
        env.agent.emit("registrationFailed", {response})
        env.timers.forEach((timer) => timer.callback())
        return env.registrations
    }
    assert.equal(failed({status_code: 403}), 0)
    assert.equal(failed({status_code: 503}), 1)
    assert.equal(failed(null), 2)
    env.agent.emit("registrationFailed", {response: null})
    env.agent.emit("registered")
    env.timers.at(-1).callback()
    assert.equal(env.registrations, 2)
})

test("a mute pressed before the microphone opens is applied", async () => {
    const {env, phone} = await mount()
    const session = await env.incoming()
    phone._onClickAcceptIncoming()
    phone._onClickMicrophoneMute()
    assert.equal(session.track, "missing")
    session.isMicrophoneOpen = true
    session.emit("accepted", {})
    assert.equal(session.track, "muted")
})

test("a key pressed before the answer goes out raises no error", async () => {
    const {env, phone} = await mount()
    const session = await env.incoming()
    phone._onClickAcceptIncoming()
    session.sendDTMF = () => { throw new Error("Invalid status: 5") }
    phone._onInputPhoneNumber({data: "1"})
})

test("an answer that arrives after the caller hung up opens no call", async () => {
    const {env, phone} = await mount({id: 1})
    const session = await env.incoming()
    session.emit("failed", {cause: "Canceled"})
    await flush()
    env.receive("bcAnswerCall", {id: 1, callerId: {}, isPartner: false})
    assert.equal(phone.state.inCall, false)
})

test("a call or the history closes the contact search", async () => {
    const {env, phone} = await mount()
    const search = () => {
        phone.phoneInput().value = "Cust"
        phone._onInputPhoneNumber({data: "t"})
        assert.equal(phone.state.isContactList, true)
    }
    search()
    phone._onClickHistory()
    assert.equal(phone.state.isContactList, false)
    phone._onClickPhone()
    search()
    env.receive("bcStartCall", {id: 2, callerId: {}, isPartner: false})
    assert.equal(phone.state.isContactList, false)
})

test("a video call is answered without a camera, and only once", async () => {
    const {env, phone} = await mount()
    const session = await env.incoming()
    phone._onClickAcceptIncoming()
    env.receive("bcAnswerCall", {id: 1, callerId: {}, isPartner: false})
    assert.equal(session.answers, 1)
    assert.equal(session.options.mediaConstraints.video, false)
})

test("a new remote stream keeps the buttons of an answered call", async () => {
    const {env, phone} = await mount()
    const session = await env.incoming()
    phone._onClickAcceptIncoming()
    session.emit("accepted", {})
    const connection = new EventEmitter()
    connection.addEventListener = connection.on
    session.emit("peerconnection", {peerconnection: connection})
    connection.emit("addstream", {stream: {}})
    assert.equal(phone.state.phone_status, phone.status.accepted)
})

test("a tab opened during the lookup closes the phone after the call", async () => {
    const {env, phone} = await mount({id: 2})
    env.receive("bcSync", {id: 1, callerId: {}, isPartner: false, inIncoming: false, phoneStatus: "ended"})
    env.receive("bcStartCall", {id: 1, callerId: {}, isPartner: false})
    assert.equal(phone.state.inIncoming, true)
    env.receive("bcEndCall")
    assert.equal(phone.state.isDisplay, false)
})

test("a tab whose leg is about to end does not describe the call", async () => {
    const {env} = await mount()
    await env.incoming()
    env.receive("bcAnswerCall", {id: 2, callerId: {}, isPartner: false})
    env.sent.length = 0
    env.receive("bcNewTab", {id: 3})
    assert.deepEqual(env.sent, [])
})

test("backspace right after typing keeps the call buttons of the search", async () => {
    const {env, phone} = await mount()
    const events = []
    env.bus.trigger = (name, detail) => events.push([name, detail])
    phone.state.phoneNumber = "Cu"
    phone.state.isContactList = true
    phone._onClickBackSpace()
    assert.equal(JSON.stringify(events), JSON.stringify([
        ["busContactSetState", {isContact: true}], ["busContactSearchQuery", {searchQuery: "C"}],
    ]))
})

test("closing the tab that rings moves the ringtone to the remaining one", async () => {
    const {env, phone} = await mount()
    env.receive("bcNewTab", {id: 2})
    await env.incoming()
    env.receive("bcRinging")
    assert.ok(!env.played.includes(phone.incomingPlayer))
    env.receive("bcCloseTab", {id: 2})
    assert.ok(env.played.includes(phone.incomingPlayer))
})

test("a caller who hangs up during the lookup leaves no ringing screen", async () => {
    let answer
    const {env, phone} = await mount({partner: () => new Promise((resolve) => { answer = resolve })})
    const session = await env.incoming()
    session.emit("failed", {cause: "Canceled"})
    await flush()
    answer({id: 3, name: "Example"})
    await flush()
    assert.equal(phone.state.inIncoming, false)
    assert.equal(phone.state.inCall, false)
    assert.ok(!env.played.includes(phone.incomingPlayer))
})

test("a failed contact lookup does not silence the call", async () => {
    const {env, phone} = await mount({partner: async () => { throw new Error("offline") }})
    await env.incoming()
    assert.equal(phone.state.inIncoming, true)
    assert.equal(phone.state.callerId.displayNumber, "+12025550101")
})

test("a call held by another tab is not replaced by a second one", async () => {
    const {env, phone} = await mount()
    env.receive("bcSync", {id: 9, callerId: {displayNumber: "102"}, phoneStatus: "accepted"})
    const session = await env.incoming()
    assert.equal(session.ended, true)
    assert.equal(phone.session, null)
    assert.equal(phone.state.callerId.displayNumber, "102")
})

test("a tab opened while the phone rings can answer for the owner", async () => {
    const owner = await mount({id: 1})
    const session = await owner.env.incoming()
    owner.env.sent.length = 0
    owner.env.receive("bcNewTab", {id: 2})
    const sync = owner.env.sent.find((m) => m.event === "bcSync")

    const other = await mount({id: 2})
    other.env.receive("bcSync", sync.params)
    assert.equal(other.phone.state.inIncoming, true)
    other.phone._onClickAcceptIncoming()
    const accepted = other.env.sent.find((m) => m.event === "bcAnswerCall")
    owner.env.receive("bcAnswerCall", accepted.params)
    assert.equal(session.answers, 1)
})

test("declining a call does not mute the end of the next one", async () => {
    const {env, phone} = await mount()
    await env.incoming()
    await phone._onClickRejectIncoming()
    await flush()
    const next = await env.incoming()
    phone._onClickAcceptIncoming()
    env.sent.length = 0
    next.emit("ended", {cause: "Terminated"})
    await flush()
    assert.ok(env.sent.some((m) => m.event === "bcEndCall"))
})

test("a double click dials once and removes number formatting", async () => {
    const {env, phone} = await mount()
    await Promise.all([
        phone.prepareCall({phone: "+1 (202) 555-0144"}), phone.prepareCall({phone: "+1 (202) 555-0144"}),
    ])
    assert.deepEqual(env.dialled, ["sip:+12025550144"])
    assert.equal(phone.dialNumber("john.doe"), "john.doe")
    assert.equal(phone.dialNumber("*43"), "*43")
    assert.equal(phone.dialNumber("089/123 456"), "089123456")
    assert.equal(phone.dialNumber("+44 (0)20 7946 0958"), "+442079460958")
    assert.equal(phone.dialNumber("+39 (0)6 1234 5678"), "+390612345678")
})

test("a target JsSIP rejects closes the call screen", async () => {
    const {env, phone} = await mount()
    env.badTarget = true
    await phone.prepareCall({phone: "101"})
    assert.equal(phone.state.inCall, false)
    assert.equal(env.notices.length, 1)
})

test("a refused call is explained even with call popups off", async () => {
    const {env, phone} = await mount()
    phone.state.registered = false
    await phone.prepareCall({phone: "101"})
    assert.equal(env.notices.length, 1)
    assert.deepEqual(env.dialled, [])
})

test("the lowercase answer-after header answers only a call that still rings", async () => {
    const headers = {"Call-Info": [{raw: "<sip:>;answer-after=2"}]}
    const {env} = await mount()
    const session = await env.incoming(headers)
    const timer = env.timers.find((t) => t.delay === 2000)
    timer.callback()
    assert.equal(session.answers, 1)
    timer.callback()
    assert.equal(session.answers, 1)
})

test("only one of two ringing tabs auto-answers", async () => {
    const headers = {"Answer-Mode": [{raw: "Auto"}]}
    const first = await mount({id: 1})
    first.env.receive("bcNewTab", {id: 2})
    const last = await mount({id: 2})
    const waiting = await first.env.incoming(headers)
    const answered = await last.env.incoming(headers)
    assert.equal(answered.answers, 1)
    assert.equal(waiting.answers, 0)
    const {params} = last.env.sent.find((m) => m.event === "bcAnswerCall")
    first.env.receive("bcAnswerCall", params)
    first.env.timers.forEach((timer) => timer.callback())
    assert.equal(waiting.answers, 0)

    // The platform may ring a single tab that is not the last one.
    const alone = await mount({id: 1})
    alone.env.receive("bcNewTab", {id: 2})
    const session = await alone.env.incoming(headers)
    alone.env.timers.forEach((timer) => timer.callback())
    assert.equal(session.answers, 1)
})

test("a call that ends at once is not reopened by the tab that mirrored it", async () => {
    const {env, phone} = await mount()
    const session = await env.incoming()
    env.receive("bcAnswerCall", {id: 2, callerId: {}, isPartner: false})
    session.emit("failed", {cause: "Canceled"})
    await flush()
    env.receive("bcEndCall")
    env.timers.forEach((timer) => timer.callback())
    assert.equal(phone.state.inCall, false)
})

test("a tab whose leg is cancelled late still declines a second call", async () => {
    const {env, phone} = await mount()
    const session = await env.incoming()
    env.receive("bcAnswerCall", {id: 2, callerId: {displayNumber: "102"}, isPartner: false})
    env.timers.forEach((timer) => timer.callback())
    session.emit("failed", {cause: "Canceled"})
    await flush()
    assert.equal(phone.state.inCall && !phone.state.inIncoming, true)
    const second = await env.incoming()
    assert.equal(second.ended, true)
    // Another ringing tab dropping out leaves the call. Its owner ends it.
    env.receive("bcSipSession", {id: 3, action: "pop"})
    assert.equal(phone.state.inCall, true)
    env.receive("bcSipSession", {id: 2, action: "pop"})
    assert.equal(phone.state.inCall, false)
})

test("a ringing tab can answer again when the other answer falls through", async () => {
    const {env, phone} = await mount()
    const session = await env.incoming()
    env.receive("bcAnswerCall", {id: 2, callerId: {}, isPartner: false})
    assert.equal(phone.state.inCall && !phone.state.inIncoming, true)
    const rings = env.played.filter((p) => p === phone.incomingPlayer).length
    env.receive("bcSipSession", {id: 2, action: "pop"})
    assert.equal(phone.state.inIncoming, true)
    assert.equal(env.played.filter((p) => p === phone.incomingPlayer).length, rings + 1)
    phone._onClickAcceptIncoming()
    assert.equal(session.answers, 1)
})

test("the end of a call takes the contact list out of forward mode", async () => {
    const {env, phone} = await mount()
    const events = []
    phone.bus.trigger = (name, detail) => events.push([name, detail])
    const session = await env.incoming()
    phone._onClickAcceptIncoming()
    phone._onClickForward()
    session.emit("ended", {cause: "Terminated"})
    await flush()
    const [, mode] = events.filter(([name]) => name === "busContactSetState").at(-1)
    assert.ok(!mode.isForward)
})

test("declined and second calls are refused as busy", async () => {
    const {env, phone} = await mount()
    const declined = await env.incoming()
    await phone._onClickRejectIncoming()
    await flush()
    assert.equal(declined.code, 486)
    const hidden = await env.incoming()
    await phone._busPhoneHangUp()
    await flush()
    assert.equal(hidden.code, 486)
    const active = await env.incoming()
    phone._onClickAcceptIncoming()
    assert.equal((await env.incoming()).code, 486)
    await phone._onClickEndCall()
    assert.equal(active.code, undefined)
})

test("answering stops the ringtone before the call connects", async () => {
    const {env, phone} = await mount()
    await env.incoming()
    const before = phone.incomingPlayer.pauses || 0
    phone._onClickAcceptIncoming()
    assert.equal(phone.incomingPlayer.pauses, before + 1)
})

test("a tab rings when the last tab does not reply", async () => {
    const rings = async (reply) => {
        const {env, phone} = await mount({id: 1})
        env.receive("bcNewTab", {id: 2})
        await env.incoming()
        assert.ok(!env.played.includes(phone.incomingPlayer))
        if (reply) env.receive("bcRinging")
        env.timers.forEach((timer) => timer.callback())
        return env.played.includes(phone.incomingPlayer)
    }
    assert.equal(await rings(false), true)
    assert.equal(await rings(true), false)
})

test("every favourite is loaded", () => {
    const Favorites = runInNewContext(read("js/utils.js") + read("components/favorites/favorites.js") + "\nFavorites", {
        Component: class {}, t, useProps: () => ({bus: {}}), user: {userId: 7},
    })
    const list = new Favorites()
    list.state = {}
    let options
    list.orm = {searchRead: async (model, domain, fields, kwargs) => { options = kwargs; return [] }}
    list.getFavorites()
    assert.equal(options?.limit, undefined)
})

test("a late ring request does not play over an answered call", async () => {
    const {env, phone} = await mount({id: 1})
    env.receive("bcNewTab", {id: 2})
    await env.incoming()
    env.receive("bcRing", {id: 1})
    assert.equal(env.played.filter((p) => p === phone.incomingPlayer).length, 1)
    phone._onClickAcceptIncoming()
    env.receive("bcRing", {id: 1})
    assert.equal(env.played.filter((p) => p === phone.incomingPlayer).length, 1)
})

test("another tab's call does not replace the caller of a ringing session", async () => {
    let finish
    const {env, phone} = await mount({partner: () => new Promise((resolve) => { finish = resolve })})
    await env.incoming()
    env.receive("bcSync", {id: 2, callerId: {displayNumber: "102"}, phoneStatus: "connecting"})
    assert.equal(phone.state.inCall, false)
    finish({id: 5, name: "Caller"})
    await flush()
    assert.equal(phone.state.callerId.partnerName, "Caller")
})

test("each key tone releases its audio context", () => {
    const node = () => ({frequency: {}, gain: {}, connect() {}, disconnect() {}, start() {}})
    let closed = 0
    const dialTone = runInNewContext(read("js/utils.js") + "\ndialTone", {
        setTimeout: (callback) => callback(),
        window: {AudioContext: class {
            createOscillator() { return node() }
            createGain() { return node() }
            close() { closed++ }
        }},
    })
    dialTone("5")
    assert.equal(closed, 1)
})

test("a slow outgoing lookup does not rename an incoming caller", async () => {
    let finish
    const {env, phone} = await mount({partner: (number) => number === "101"
        ? new Promise((resolve) => { finish = resolve }) : Promise.resolve({id: 5, name: "Caller"})})
    const dialing = phone.prepareCall({phone: "101"})
    await env.incoming()
    finish({id: 6, name: "Callee"})
    await dialing
    assert.equal(phone.state.callerId.partnerName, "Caller")
    assert.deepEqual(env.dialled, [])
})

test("typed tones follow the entered character, not the released key", async () => {
    const {env, phone} = await mount()
    const session = await env.incoming()
    phone._onClickAcceptIncoming()
    phone._onInputPhoneNumber({data: "#"})
    phone._onEnterPhoneNumber({key: "3"})
    assert.equal(session.tones, "#")
})

test("a colleague opens as their own contact", async () => {
    const {phone} = await mount({colleague: {id: 4, name: "Colleague", user: [8, "Colleague"], partner_id: 12}})
    await phone.searchPartner("102")
    assert.equal(phone.state.isPartner, true)
    assert.equal(phone.state.callerId.partnerId, 12)
})

test("a slow contact lookup does not keep the phone silent", async () => {
    let finish
    const {env, phone} = await mount({partner: () => new Promise((resolve) => { finish = resolve })})
    await env.incoming()
    assert.equal(phone.state.inIncoming, false)
    env.timers.forEach((timer) => timer.callback())
    await flush()
    assert.equal(phone.state.inIncoming, true)
    assert.equal(phone.state.callerId.displayNumber, "+12025550101")
    assert.ok(env.played.includes(phone.incomingPlayer))
    finish({id: 5, name: "Caller"})
    await flush()
    assert.equal(phone.state.callerId.partnerName, "Caller")
})

test("masking covers callers without a contact, and no number skips the lookup", async () => {
    const {env, phone} = await mount({config: {mask_call_number: true}})
    await phone.searchPartner("+12025550101")
    assert.match(phone.state.callerId.displayNumber, /\*\*/)
    env.lookups.length = 0
    await phone.searchPartner(null)
    assert.deepEqual(env.lookups, [])
})

test("an out-of-range ring volume does not stop the phone", async () => {
    const {phone} = await mount({config: {phone_ring_volume: 250}})
    assert.equal(phone.incomingPlayer.volume, 1)
})

test("a phone that cannot load its settings leaves the web client running", async () => {
    const service = runInNewContext(read("js/core.js") + "\nphoneService", {
        PhoneSysTray: {}, Phone: {}, EventBus: class {},
        document: {location: {pathname: "/odoo"}}, console: {error() {}},
        user: {userId: 7, hasGroup: async () => true},
        registry: {category: () => ({add() {}})},
    })
    const orm = {call: async () => { throw new Error("server error") }}
    assert.equal(await service.start({}, {orm}), undefined)
})

test("the STUN server reaches the peer connection", async () => {
    const {env, phone} = await mount()
    const servers = '{"iceServers":[{"urls":"stun:stun.example.com:3478"}]}'
    assert.equal(JSON.stringify(phone.pcConfig), servers)
    const session = await env.incoming()
    phone._onClickAcceptIncoming()
    assert.equal(JSON.stringify(session.options.pcConfig), servers)
    assert.match(env.configuration.contact_uri, /;transport=ws$/)
})

test("losing the registration sends click-to-call to the desk phone", async () => {
    const {env} = await mount()
    assert.equal(env.bus.phoneRegistered, true)
    env.agent.emit("disconnected")
    assert.equal(env.bus.phoneRegistered, false)
})

test("a fast Enter dials the whole number", async () => {
    const {env, phone} = await mount()
    phone.phoneInput().value = "+12025550144"
    phone._onEnterPhoneNumber({key: "Enter"})
    await flush()
    assert.deepEqual(env.dialled, ["sip:+12025550144"])
    phone.phoneInput().value = "John Smith"
    await phone.endCall()
    phone.session = null
    phone._onEnterPhoneNumber({key: "Enter"})
    await flush()
    assert.equal(env.dialled.length, 1)
})

test("a forwarded call stays on screen until the other side takes it", async () => {
    const {env, phone} = await mount()
    const session = await env.incoming()
    phone._onClickAcceptIncoming()
    phone._onClickForward()
    await phone._busPhoneMakeForward("+12025550144")
    assert.equal(session.referred, "+12025550144")
    assert.equal(phone.state.inCall, true)
    assert.equal(phone.state.isForward, false)
    session.referEvents.failed()
    assert.equal(env.notices.length, 1)
    assert.equal(session.ended, false)
    session.referEvents.accepted()
    assert.equal(session.ended, true)
    session.referEvents.failed()
    assert.equal(env.notices.length, 1)
})

test("another tab forwards through the owner of the call", async () => {
    const {env, phone} = await mount()
    env.receive("bcSync", {id: 9, callerId: {}, phoneStatus: "accepted"})
    await phone._busPhoneMakeForward("102")
    assert.equal(env.sent.at(-1).event, "bcTransfer")

    const owner = await mount({id: 9})
    const session = await owner.env.incoming()
    owner.phone._onClickAcceptIncoming()
    owner.env.receive("bcTransfer", {phoneNumber: "102"})
    assert.equal(session.referred, "102")

    // The owner may be in the background: the user looks at the other tab.
    session.referEvents.failed()
    const failure = owner.env.sent.find((m) => m.event === "bcForwardFailed")
    env.receive(failure.event, failure.params)
    assert.equal(env.notices.length, 1)
    env.receive("bcEndCall")
    env.receive(failure.event, failure.params)
    assert.equal(env.notices.length, 1)
})

test("the forward button works again after another tab was opened", async () => {
    const {env, phone} = await mount()
    await env.incoming()
    phone._onClickAcceptIncoming()
    for (const leave of ["_onClickPhone", "_onClickFavorites", "_onClickHistory", "toggleDisplay"]) {
        phone._onClickForward()
        phone[leave]()
        assert.equal(phone.state.isForward, false, leave)
        phone._onClickForward()
        assert.equal(phone.state.isContacts, true, leave)
        assert.equal(phone.state.isFavorites || phone.state.isCalls, false, leave)
        phone._onClickDialingPanel()
    }
})

/** The contact list on a fake server, in forward mode. */
function contacts({users = [], partners = [], others = null} = {}) {
    const sent = [], requests = []
    const bus = {trigger: (name, detail) => sent.push([name, detail]), hasOtherProviders: Boolean(others)}
    const Contacts = runInNewContext(read("js/utils.js") + read("components/contacts/contacts.js") + "\nContacts", {
        Component: class {}, t, useProps: () => ({bus, isForward: true}),
    })
    const list = new Contacts()
    list.state = {partners: [], users: []}
    list.orm = {
        searchRead: async (...args) => { requests.push(args); return partners },
        call: async (...args) => {
            requests.push(args)
            return args[1] === "get_user_by_exten_number" ? others[args[2][0]] || false : users
        },
    }
    return {list, sent, requests}
}

test("a forward keeps the plus that outside numbers need", () => {
    const {list, sent} = contacts()
    list._onInputContact({target: {value: "+1 (202) 555-0144"}})
    list._onEnterContact({key: "Enter"})
    assert.deepEqual(sent, [["busPhoneMakeForward", "+12025550144"]])
})

test("Enter uses the only match and never dials a name", async () => {
    const colleague = contacts({users: [{id: 1, name: "Colleague", exten_number: "102"}]})
    colleague.list._onInputContact({target: {value: "Coll"}})
    colleague.list._onEnterContact({key: "Enter"})
    assert.deepEqual(colleague.sent, [])
    await flush()
    colleague.list._onEnterContact({key: "Enter"})
    assert.deepEqual(colleague.sent, [["busPhoneMakeForward", "102"]])

    const customer = contacts({partners: [{id: 2, name: "Customer", phone_sanitized: "+12025550144"}]})
    customer.list._onInputContact({target: {value: "Cust"}})
    await flush()
    customer.list._onEnterContact({key: "Enter"})
    assert.deepEqual(customer.sent, [["busPhoneMakeForward", "+12025550144"]])
    const [, domain] = customer.requests.find(([model]) => model === "res.partner")
    assert.ok(domain.includes("|"), "a customer matches by name or by number")
})

test("Enter forwards a short number as typed", async () => {
    const enter = async (value) => {
        const {list, sent} = contacts({partners: [{id: 2, name: "Customer", phone_sanitized: "+12025551024"}]})
        list._onInputContact({target: {value}})
        await flush()
        list._onEnterContact({key: "Enter"})
        return sent[0][1]
    }
    assert.equal(await enter("102"), "102")
    assert.equal(await enter("(202) 555-1024"), "+12025551024")
})

test("colleagues are offered only with a VoiceTel extension", async () => {
    const users = [
        {id: 1, name: "Both", exten_number: "101"},
        {id: 2, name: "Other provider", exten_number: "102"},
        {id: 3, name: "Same number", exten_number: "103"},
        {id: 4, name: "No extension", exten_number: ""},
    ]
    const found = async (options) => {
        const {list, requests} = contacts({users, ...options})
        list._onInputContact({target: {value: "o"}})
        for (let i = 0; i < 3; i++) await flush()
        assert.deepEqual(requests.map(([, method]) => method).filter((m) => typeof m === "string")[0], "search_directory")
        return JSON.stringify(list.state.users.map((user) => [user.id, user.exten_number]))
    }
    assert.equal(await found(), '[[1,"101"],[2,"102"],[3,"103"]]')
    const others = {
        101: {id: 1, voicetel_exten_number: "201"},
        102: {id: 2, voicetel_exten_number: false},
        103: {id: 9, voicetel_exten_number: "103"},
    }
    assert.equal(await found({others}), '[[1,"201"]]')
})

test("reject reacts to the whole button", () => {
    const template = readFileSync(new URL("../static/src/components/phone/phone.xml", import.meta.url), "utf8")
    assert.match(template, /<button[^>]*aria-label="Reject call"[^>]*t-on-click="this\._onClickRejectIncoming"/)
})

/** The click handler of the phone field, on a fake server. */
function phoneField(services = {}) {
    let patched
    runInNewContext(read("widgets/phone_field/phone_field.js"), {
        PhoneField: class {}, useService() {}, patch: (target, methods) => { patched = methods },
    })
    const requests = []
    const record = {resModel: "res.partner", resId: 9, data: {phone: "101"}}
    record.model = {config: {resModel: "res.partner", resId: 1},
                    mutex: {getUnlockedDef: async () => { record.data.phone = "102" }}}
    // patch() replaces the prototype methods, so super is whatever was there before.
    Object.setPrototypeOf(patched, {
        _onClickCallButton: () => "asterisk",
        get actionButtons() { return [{name: "Call", icon: "phone", href: "tel:101"}, {name: "SMS"}] },
    })
    const field = {
        props: {name: "phone", record},
        env: {services}, voicetelOrm: {call: async (...args) => { requests.push(args[2]) }},
    }
    Object.setPrototypeOf(field, patched)
    return {field, requests, click: () => field._onClickCallButton({preventDefault() {}})}
}

test("click-to-call uses the web phone only while it is registered", async () => {
    const dialled = []
    const bus = {phoneRegistered: true, trigger: (name, {phone}) => dialled.push(phone)}
    const {requests, click} = phoneField({connect_voicetel_phone: bus})
    await click()
    assert.deepEqual(dialled, ["102"])
    bus.phoneRegistered = false
    await Promise.all([click(), click()])
    assert.equal(dialled.length, 1)
    assert.equal(JSON.stringify(requests), '[["102","res.partner",9]]')
})

test("click-to-call leaves users of the Asterisk web phone to its handler", async () => {
    assert.equal(await phoneField({connect_asterisk_phone: {}}).click(), "asterisk")
})

test("the Call button of the phone field is bound to click-to-call", async () => {
    const {field, requests} = phoneField()
    const [call, sms] = field.actionButtons
    assert.equal(call.href, undefined)
    assert.equal(sms.name, "SMS")
    await call.onSelected({preventDefault() {}})
    assert.equal(JSON.stringify(requests), '[["102","res.partner",9]]')
})

test("the phone uses its own registry keys and respects the selected provider", async () => {
    const start = async (selected, installed = ["twilio", "voicetel"]) => {
        const keys = []
        const replies = {
            voicetel_get_phone_settings: {phone_enabled: true},
            fields_get: {originate_provider: {selection: installed.map((key) => [key, key])}},
            get_voicetel_sip_user_config: {user_config: {}},
        }
        const service = runInNewContext(read("js/core.js") + "\nphoneService", {
            PhoneSysTray: {}, Phone: {}, EventBus: class {},
            document: {location: {pathname: "/odoo"}}, console,
            user: {userId: 7, hasGroup: async () => true},
            registry: {category: () => ({add: (key) => keys.push(key)})},
        })
        const bus = await service.start({}, {orm: {
            call: async (model, method) => replies[method],
            searchRead: async () => [{id: 1, originate_provider: selected}],
        }})
        return {keys, bus}
    }
    const {keys, bus} = await start("voicetel")
    assert.deepEqual(keys, ["connect_voicetel_phone", "connect_voicetel.tray", "connect_voicetel.phone"])
    assert.ok(bus)
    assert.equal(bus.hasOtherProviders, true)
    assert.equal((await start("twilio")).bus, null)
    assert.equal((await start(false)).bus, null, "several providers and none selected")
    const single = await start(false, ["voicetel"])
    assert.equal(single.bus.hasOtherProviders, false)
    assert.equal((await mount()).env.channel, "connect_voicetel.phone")
})

test("the tray styles apply to the wrapper the template renders", () => {
    const tray = (name) => readFileSync(new URL("../static/src/components/tray/" + name, import.meta.url), "utf8")
    const wrapper = tray("tray.xml").match(/t-name="connect_voicetel\.menu"[^>]*class="([^"]*)"/)[1]
    assert.ok(tray("tray.scss").startsWith(`.${wrapper} {`))
})
