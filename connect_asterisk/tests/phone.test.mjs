import test from "node:test"
import assert from "node:assert/strict"
import {readFileSync} from "node:fs"
import {EventEmitter} from "node:events"
import {runInNewContext} from "node:vm"

const read = (path) => readFileSync(new URL("../static/src/" + path, import.meta.url), "utf8")
    .replace(/^import .*$/gm, "").replace(/^export /gm, "")

/** The OWL 1 namespace used by Odoo 15 components. */
const owl = (Component, hooks = {}) => ({Component, markup: (text) => text, hooks: {
    useState: (value) => value, useRef: () => ({el: null}), onWillStart() {}, onMounted() {}, ...hooks,
}})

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
        call(target) {
            env.dialled.push(target)
            if (env.badTarget) throw new TypeError("Invalid target")
            return new Session("outgoing")
        },
    })
    const services = {
        orm: {
            async call(model, method, args) {
                if (method === "get_sip_user_config") {
                    return {
                        user_config: {sip_user: "101", sip_password: "synthetic"},
                        phone_config: {phone_ring_volume: 100, call_popup_is_enabled: false, ...config},
                    }
                }
                if (method === "asterisk_get_phone_settings") {
                    return {user_agent: {
                        phone_sip_protocol: "wss", phone_sip_proxy: "pbx.example.com",
                        phone_websocket: "wss://pbx.example.com/ws", phone_realm: "asterisk",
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
    const Phone = runInNewContext(read("js/utils.js") + read("components/phone/phone.js") + "\nPhone", {
        owl: owl(class { constructor(props) { this.props = props } setup() {} }, {
            useRef: () => ({el: element()}),
            onWillStart: (callback) => { hooks.start = callback },
            onMounted: (callback) => { hooks.mounted = callback },
        }),
        ConnectBrand: {}, Recents: {}, Favorites: {}, Contacts: {},
        user: {userId: 7}, _t: (text) => text, sprintf: (text, value) => text.replace("%s", () => value),
        loadAssets: async () => {}, useService: (name) => services[name], useDebounced: (callback) => callback,
        Audio: function () { return element() },
        BroadcastChannel: class { constructor(name) { env.channel = name } postMessage(message) { env.sent.push(message) } },
        JsSIP: {
            WebSocketInterface: class {}, debug: {enable() {}, disable() {}},
            UA: function () { return agent },
        },
        document: {createElement: element, addEventListener() {}},
        window: {addEventListener: (name, callback) => { env.windowEvents[name] = callback }},
        navigator: {userAgent: "Chrome", permissions: {query: async () => ({state: "granted"})}},
        localStorage: {getItem: () => null, setItem() {}},
        console: {log() {}, error() {}},
        setTimeout: (callback, delay) => env.timers.push({callback, delay}),
        clearTimeout: (id) => { if (id) env.timers[id - 1].callback = () => {} },
        setInterval: () => 0, clearInterval() {},
    })
    const phone = new Phone({bus: {trigger() {}, addEventListener() {}}})
    phone.setup()
    phone.id = id
    phone.windows = [id]
    await hooks.start()
    hooks.mounted()
    phone.state.registered = true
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
    answer() { this.answers++ }
    isInProgress() { return !this.answers && !this.ended }
    mute() {}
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
    assert.equal(other.phone.screen, "incoming")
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
    assert.deepEqual(env.notices, ["Cannot call 101"])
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

    // Asterisk may ring a single tab that is not the last one.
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
    assert.equal(phone.screen, "incall")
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
    assert.equal(phone.screen, "incall")
    const rings = env.played.filter((p) => p === phone.incomingPlayer).length
    env.receive("bcSipSession", {id: 2, action: "pop"})
    assert.equal(phone.screen, "incoming")
    assert.equal(env.played.filter((p) => p === phone.incomingPlayer).length, rings + 1)
    phone._onClickAcceptIncoming()
    assert.equal(session.answers, 1)
})

test("a rejected target keeps a masked number masked in the warning", async () => {
    const {env, phone} = await mount({config: {mask_call_number: true}})
    phone.userAgent.call = () => { throw new TypeError("Invalid target") }
    await phone.prepareCall({phone: "+12025550144"})
    assert.equal(env.notices.length, 1)
    assert.ok(!env.notices[0].includes("+12025550144"))
    assert.ok(env.notices[0].includes("**"))
})

test("a pasted name opens the search instead of being dialled", async () => {
    const {env, phone} = await mount()
    phone.phoneInput.el.value = "John Smith"
    phone._onInputPhoneNumber({data: "John Smith"})
    phone._onEnterPhoneNumber({key: "Enter"})
    await flush()
    assert.equal(phone.screen, "contacts")
    assert.deepEqual(env.dialled, [])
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

test("a pasted forward number is searched and used", () => {
    const Contacts = runInNewContext(read("js/utils.js") + read("components/contacts/contacts.js") + "\nContacts", {
        owl: owl(class { constructor(props) { this.props = props } }), _t: (text) => text,
    })
    const sent = []
    const list = new Contacts({bus: {trigger: (name, detail) => sent.push([name, detail])}, isForward: true})
    list.state = {partners: [], users: []}
    list.orm = {searchRead: async () => [], call: async () => []}
    for (const value of ["+12025550144", "+1 (202) 555-0144"]) {
        list._onInputContact({target: {value}})
        list._onEnterContact({key: "Enter"})
        assert.deepEqual(sent.splice(0), [["busPhoneMakeForward", "12025550144"]])
    }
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

test("a failed refresh keeps the typed supervision reason", async () => {
    const Supervisor = runInNewContext(read("components/supervisor/supervisor.js") + "\nSupervisor", {
        owl: owl(class {}), registry: {category: () => ({add() {}})}, _t: (text) => text,
    })
    const console = new Supervisor()
    console.state = {target: 5, reason: "Coaching", days: 7}
    console.request = 0
    console.notification = {add() {}}
    console.orm = {call: async () => { throw new Error("offline") }}
    await console.refresh()
    assert.equal(console.state.reason, "Coaching")
    assert.ok(console.state.error)
    console.orm = {call: async () => ({calls: []})}
    await console.refresh()
    assert.equal(console.state.target, null)
})

test("every favourite is loaded", () => {
    const Favorites = runInNewContext(read("components/favorites/favorites.js") + "\nFavorites", {
        owl: owl(class { constructor(props) { this.props = props } }), user: {userId: 7},
    })
    const list = new Favorites({bus: {}})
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

test("the keypad keeps a hyphen in a SIP user name", async () => {
    const {env, phone} = await mount()
    phone.state.phoneNumber = "john-doe"
    phone._onClickMakeCall()
    await flush()
    assert.deepEqual(env.dialled, ["sip:john-doe"])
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

test("a new tab takes over the mute and forward state", async () => {
    const owner = await mount()
    await owner.env.incoming()
    owner.phone._onClickAcceptIncoming()
    owner.phone._onClickMicrophoneMute()
    owner.phone.state.isCallForwarded = true
    owner.env.receive("bcNewTab", {id: 2})
    const other = await mount({id: 2})
    other.env.receive("bcSync", owner.env.sent.find((m) => m.event === "bcSync").params)
    assert.equal(other.phone.state.isMicrophoneMute, true)
    assert.equal(other.phone.state.isCallForwarded, true)
})

test("a colleague opens as their own contact", async () => {
    const {phone} = await mount({colleague: {id: 4, name: "Colleague", user: [8, "Colleague"], partner_id: 12}})
    await phone.searchPartner("102")
    assert.equal(phone.state.isPartner, true)
    assert.equal(phone.state.callerId.partnerId, 12)
})

test("click-to-call uses the web phone and leaves other users to the server", () => {
    let methods
    const services = {}, placed = [], server = []
    const FieldPhone = {}, ConnectPhone = {include: (value) => { methods = value }}
    // Odoo 15 adds its standard widgets after the shared one registered itself.
    const registry = new Map([["phone", FieldPhone]])
    registry.add = registry.set
    runInNewContext(read("widgets/phone_field/phone_field.js"), {
        ConnectPhone, basicFields: {FieldPhone}, fieldRegistry: registry,
        webClient: {services},
    })
    assert.equal(registry.get("phone"), ConnectPhone)
    const click = (field = {}) => {
        let prevented = false
        methods._onClickConnectCall.call({
            mode: "readonly", value: "101", model: "res.partner", res_id: 9,
            _super: () => server.push("originate"), ...field,
        }, {preventDefault() { prevented = true }})
        return prevented
    }
    click()
    assert.deepEqual([server.length, placed.length], [1, 0])
    services.connect_asterisk_phone = {trigger: (...args) => placed.push(args)}
    assert.equal(click(), true)
    assert.equal(server.length, 1)
    assert.equal(JSON.stringify(placed), '[["busPhoneMakeCall",{"phone":"101","resModel":"res.partner","resId":9}]]')
    click({mode: "edit"})
    assert.deepEqual([server.length, placed.length], [2, 1])
})

test("the click-to-call widget is part of the backend assets", () => {
    const manifest = readFileSync(new URL("../__manifest__.py", import.meta.url), "utf8")
    assert.match(manifest, /'connect_asterisk\/static\/src\/widgets\/phone_field\/\*\.js'/)
})

test("a slow contact lookup does not keep the phone silent", async () => {
    let finish
    const {env, phone} = await mount({partner: () => new Promise((resolve) => { finish = resolve })})
    await env.incoming()
    assert.equal(phone.state.inIncoming, false)
    env.timers.forEach((timer) => timer.callback())
    await flush()
    assert.equal(phone.screen, "incoming")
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

test("the phone does not share registry keys or a tab channel with other providers", async () => {
    const keys = []
    const calls = {
        asterisk_get_phone_settings: {phone_enabled: true, originate: true},
        get_sip_user_config: {user_config: {}},
    }
    const service = runInNewContext(read("js/core.js") + "\nphoneService", {
        PhoneSysTray: {}, Phone: {}, EventBus: class {},
        document: {location: {pathname: "/web"}}, console,
        user: {userId: 7, hasGroup: async () => true},
        registry: {category: () => ({add: (key) => keys.push(key)})},
    })
    await service.start({}, {orm: {call: async (model, method) => calls[method]}})
    assert.deepEqual(keys, ["connect_asterisk_phone", "connect_asterisk.tray", "connect_asterisk.phone"])
    const {env} = await mount()
    assert.equal(env.channel, "connect_asterisk.phone")
})

test("a phone that cannot load its settings leaves the web client running", async () => {
    const service = runInNewContext(read("js/core.js") + "\nphoneService", {
        PhoneSysTray: {}, Phone: {}, EventBus: class {},
        document: {location: {pathname: "/web"}}, console: {error() {}},
        user: {userId: 7, hasGroup: async () => true},
        registry: {category: () => ({add() {}})},
    })
    const orm = {call: async () => { throw new Error("server error") }}
    assert.equal(await service.start({}, {orm}), undefined)
})

test("recent calls that fail to load do not take the phone down", async () => {
    let start
    const notices = []
    const services = {
        orm: {searchRead: async () => { throw new Error("offline") }},
        notification: {add: (message) => notices.push(message)},
    }
    const Recents = runInNewContext(read("js/utils.js") + read("components/recents/recents.js") + "\nRecents", {
        owl: owl(class { constructor(props) { this.props = props } setup() {} }, {onWillStart: (callback) => { start = callback }}),
        user: {userId: 7}, useService: (name) => services[name],
        onWillDestroy() {}, console: {error() {}},
    })
    new Recents({bus: {addEventListener() {}}}).setup()
    await start()
    assert.equal(notices.length, 1)
})

test("a recent call is starred with the single record Odoo 15 accepts", async () => {
    const Recents = runInNewContext(read("js/utils.js") + read("components/recents/recents.js") + "\nRecents", {
        owl: owl(class { constructor(props) { this.props = props } }), user: {userId: 7},
    })
    const list = new Recents({bus: {}}), created = [], sent = []
    Object.assign(list, {
        bus: {trigger: (name) => sent.push(name)}, notification: {add() {}}, _getFavorites: async () => {},
        orm: {search: async () => [], create: async (model, state) => {
            if (typeof state !== "object" || Array.isArray(state)) throw new Error("state should be an object")
            created.push([model, state])
        }},
    })
    await list._onClickFavorite({stopPropagation() {}}, {number: "+12025550101", partnerId: 4})
    assert.equal(JSON.stringify(created), '[["connect.favorite",{"phone_number":"+12025550101","partner":4}]]')
    assert.deepEqual(sent, ["busCallsGetFavorites"])
})

test("the recent list masks customer numbers and keeps redial and extensions intact", () => {
    const day = {toISODate: () => "2026-01-01", toLocaleString: () => "10:00", hasSame: () => true}
    const Recents = runInNewContext(read("js/utils.js") + read("components/recents/recents.js") + "\nRecents", {
        owl: owl(class { constructor(props) { this.props = props } }),
        user: {userId: 7}, deserializeDateTime: () => day,
        luxon: {DateTime: {local: () => ({startOf: () => day})}},
    })
    const row = {id: 1, called: "101", caller: "+12025550101", caller_user: false, partner: false,
                 called_users: [7, "Me"], status: "completed", started_at: "x"}
    const present = (isMasked, values = {}) => {
        const list = new Recents({bus: {}, isMasked})
        list.user = 7
        list.favorites = []
        return list._present({...row, ...values})
    }
    const masked = present(true)
    assert.match(masked.name, /\*\*/)
    assert.match(masked.shown, /\*\*/)
    assert.equal(masked.number, "+12025550101")
    assert.equal(present(false).name, "+12025550101")
    assert.equal(present(true, {caller: "102", caller_user: [8, "Colleague"]}).shown, "102")
})

test("closing the pairing dialog keeps the page and its call", async () => {
    let pair
    const context = {owl: owl(class {}), Dialog: class {}, registry: {category: () => ({add: (name, action) => { pair = action }})}}
    runInNewContext(read("components/provisioning/provisioning.js"), context)
    const env = {services: {dialog: {add: (component, props, {onClose}) => onClose()}}}
    const next = await pair(env, {params: {url: "", login: "", password: "synthetic"}})
    assert.equal(next.type, "ir.actions.act_window_close")
})
