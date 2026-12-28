import test from "node:test"
import assert from "node:assert/strict"
import {readFileSync} from "node:fs"
import {EventEmitter} from "node:events"
import {runInNewContext} from "node:vm"

const read = (path) => readFileSync(new URL("../static/src/" + path, import.meta.url), "utf8")
const flush = async () => {
    for (let i = 0; i < 5; i++) await new Promise((resolve) => setImmediate(resolve))
}
const REASON = {CLIENT_INITIATED: 1, DUPLICATE_IDENTITY: 2, ROOM_DELETED: 5, SIGNAL_CLOSE: 9}
const audio = () => ({kind: "audio", attach: () => ({}), detach: () => []})
const callee = (status) => ({attributes: {"sip.callStatus": status}})

/** A browser with several tabs sharing Web Locks and a BroadcastChannel. */
function browser() {
    const tabs = [], locks = new Set()
    return {
        async tab({hidden = false, failure, originate} = {}) {
            const env = {rooms: [], calls: [], notices: [], timers: [], beacons: [], window: {}}
            class Room extends EventEmitter {
                constructor() {
                    super()
                    this.state = "connected"
                    this.remoteParticipants = new Map([["sip", callee("dialing")]])
                    this.localParticipant = {
                        isMicrophoneEnabled: false,
                        async setMicrophoneEnabled(value) { this.isMicrophoneEnabled = value },
                    }
                    env.rooms.push(this)
                }
                async connect() {
                    if (failure) {
                        // livekit-client emits Disconnected before it rejects.
                        this.emit("disconnected", 0)
                        throw new Error(failure)
                    }
                }
                async disconnect() { this.emit("disconnected", REASON.CLIENT_INITIATED) }
            }
            const channel = {
                close() {},
                postMessage: (data) => tabs.filter((tab) => tab !== channel)
                    .forEach((tab) => tab.onmessage({data})),
            }
            tabs.push(channel)
            const services = {
                orm: {async call(model, method, [arg]) {
                    env.calls.push([method, arg])
                    return method === "originate_call" ? originate : {ws_url: "wss://x", token: "t"}
                }},
                notification: {add: (message) => env.notices.push(message)},
                bus_service: {subscribe: (name, callback) => { env.bus = (payload) => { callback(payload); return flush() } }, start() {}},
                action: {},
            }
            const lk = {
                Room, DisconnectReason: REASON,
                RoomEvent: {
                    TrackSubscribed: "track", TrackUnsubscribed: "untrack",
                    ParticipantAttributesChanged: "attributes",
                    ParticipantDisconnected: "left", Reconnected: "reconnected", Disconnected: "disconnected",
                },
            }
            const source = read("components/phone/phone/phone.js")
                .replace(/^import .*$/gm, "").replace(/^export /gm, "")
            const props = {bus: {trigger() {}, addEventListener() {}}, config: {}}
            const Phone = runInNewContext(source + "\nLivekitPhone", {
                Component: class {},
                ConnectBrand: {}, proxy: (value) => value, t: {object() {}},
                useProps: () => props, signal: {ref: () => () => ({appendChild() {}})},
                useService: (name) => services[name],
                onMounted: (callback) => { env.mounted = callback }, onWillUnmount() {},
                Audio: class { play() { this.playing = true; return Promise.resolve() } pause() { this.playing = false } },
                BroadcastChannel: function () { return channel },
                navigator: {locks: {async request(name, options, callback) {
                    const free = !locks.has(name)
                    locks.add(name)
                    return callback(free ? {} : null)
                }}},
                document: {hidden}, console: {warn() {}},
                window: {
                    LivekitClient: lk,
                    addEventListener: (name, callback) => { env.window[name] = callback },
                },
                fetch: async (url, options) => env.beacons.push([url, options]),
                setTimeout: (callback, delay) => {
                    env.timers.push({callback, delay})
                    if (delay === 500) setTimeout(callback, 5)
                    if (delay === 0) setImmediate(callback)
                },
            })
            const phone = new Phone(props)
            phone.setup()
            env.mounted()
            return Object.assign(env, {
                phone, state: phone.state,
                ended: () => env.calls.filter(([method]) => method === "livekit_hangup_room")
                    .map(([, room]) => room),
            })
        },
    }
}
const join = (room_name) => ({action: "join", room_name, number: "+15550001"})
const ring = (room_name) => ({action: "ring", room_name, number: "+15550002"})

test("an outbound call is answered by the SIP status, not by the early track", async () => {
    const tab = await browser().tab()
    await tab.bus(join("out-1"))
    await flush()
    const [room] = tab.rooms
    room.emit("track", audio(), {}, callee("dialing"))
    assert.equal(tab.state.status, "dialing")
    assert.equal(tab.phone.ringback.playing, true)
    room.emit("attributes", {}, callee("ringing"))
    room.emit("attributes", {}, {attributes: {}})
    assert.equal(tab.state.status, "dialing")
    room.emit("attributes", {}, callee("active"))
    assert.equal(tab.state.status, "in-call")
    assert.equal(tab.phone.ringback.playing, false)
})

test("one tab joins a click-to-call room and the visible tab goes first", async () => {
    const shared = browser()
    const background = await shared.tab({hidden: true}), visible = await shared.tab()
    background.bus(join("out-1"))
    visible.bus(join("out-1"))
    await new Promise((resolve) => setTimeout(resolve, 20))
    await flush()
    assert.equal(visible.rooms.length, 1)
    assert.equal(background.rooms.length, 0)
    assert.equal(background.state.status, "idle")
})

test("answering in one tab stops the ringing in the others", async () => {
    const shared = browser()
    const first = await shared.tab(), second = await shared.tab()
    await first.bus(ring("did-1-a"))
    await second.bus(ring("did-1-a"))
    await first.phone.accept()
    assert.equal(first.state.status, "in-call")
    assert.equal(second.state.status, "idle")
    assert.equal(second.phone.ringtone.playing, false)
    assert.deepEqual(second.ended(), [])
})

test("a second call ends the first carrier leg", async () => {
    const tab = await browser().tab()
    await tab.bus(join("out-1"))
    await tab.bus(join("out-2"))
    await flush()
    assert.deepEqual(tab.ended(), ["out-1"])
    assert.equal(tab.state.roomName, "out-2")
    assert.equal(tab.phone.room, tab.rooms[1])
})

test("ending the first call does not reset the call that replaces it", async () => {
    const tab = await browser().tab()
    await tab.bus(join("out-1"))
    const second = tab.phone.joinCall(join("out-2"))
    // The server deletes the first room before the second one is ready.
    tab.rooms[0].emit("disconnected", REASON.ROOM_DELETED)
    await second
    assert.equal(tab.state.roomName, "out-2")
    assert.equal(tab.state.status, "dialing")
    assert.equal(tab.phone.room, tab.rooms[1])
})

test("a late widget dial does not replace a newer click-to-call", async () => {
    let answer
    const originate = new Promise((resolve) => { answer = resolve })
    const tab = await browser().tab({originate})
    tab.state.number = "+15550001"
    const dial = tab.phone.dial()
    await tab.bus(join("out-2"))
    answer(join("out-1"))
    await dial
    assert.deepEqual(tab.ended(), ["out-1"])
    assert.equal(tab.state.roomName, "out-2")
})

test("an answer in another browser stops the ringing but not the call itself", async () => {
    const answering = await browser().tab(), other = await browser().tab()
    await answering.bus({action: "ring", room_name: "did-1-a"})
    await other.bus({action: "ring", room_name: "did-1-a"})
    await answering.phone.accept()
    for (const tab of [answering, other]) {
        await tab.bus({action: "answered", room_name: "did-1-a"})
        assert.deepEqual(tab.ended(), [])
    }
    assert.equal(other.state.status, "idle")
    assert.equal(answering.state.status, "in-call")
})

test("answering in one tab keeps a call that is active in another", async () => {
    const shared = browser()
    const busy = await shared.tab(), idle = await shared.tab()
    await busy.phone.joinCall(join("out-1"))
    await busy.bus(ring("did-1-a"))
    await idle.bus(ring("did-1-a"))
    await idle.phone.accept()
    assert.equal(idle.state.status, "in-call")
    assert.equal(busy.state.roomName, "out-1")
    assert.deepEqual(busy.ended(), [])
})

test("click-to-call opened in one tab replaces the call of another", async () => {
    const shared = browser()
    const background = await shared.tab({hidden: true}), visible = await shared.tab()
    await background.phone.joinCall(join("out-1"))
    background.bus(join("out-2"))
    visible.bus(join("out-2"))
    await new Promise((resolve) => setTimeout(resolve, 20))
    await flush()
    assert.equal(visible.state.roomName, "out-2")
    assert.deepEqual(background.ended(), ["out-1"])
    assert.equal(background.state.status, "idle")
})

test("a full reconnect keeps the call unless the far end left meanwhile", async () => {
    for (const returns of [true, false]) {
        const tab = await browser().tab()
        await tab.bus(join("out-1"))
        const [room] = tab.rooms
        // livekit-client drops the participants before it changes the state.
        room.remoteParticipants.clear()
        room.emit("left")
        room.state = "reconnecting"
        await flush()
        assert.deepEqual(tab.ended(), [])
        if (returns) room.remoteParticipants.set("sip", callee("active"))
        room.state = "connected"
        room.emit("reconnected")
        await flush()
        assert.deepEqual(tab.ended(), returns ? [] : ["out-1"])
    }
})

test("the far end hanging up ends the call", async () => {
    const tab = await browser().tab()
    await tab.bus(join("out-1"))
    tab.rooms[0].remoteParticipants.clear()
    tab.rooms[0].emit("left")
    await flush()
    assert.deepEqual(tab.ended(), ["out-1"])
})

test("a call started from the widget joins its own room", async () => {
    const tab = await browser().tab({originate: join("out-1")})
    tab.state.number = "+15550001"
    await tab.phone.dial()
    assert.equal(tab.rooms.length, 1)
    assert.equal(tab.state.status, "dialing")
})

test("a failed connection is reported and ends the carrier leg", async () => {
    const tab = await browser().tab({failure: "no route"})
    await tab.bus(join("out-1"))
    await flush()
    assert.deepEqual(tab.notices, ["no route"])
    assert.deepEqual(tab.ended(), ["out-1"])
    assert.equal(tab.state.status, "idle")
})

test("a lost connection ends the call, another device taking over does not", async () => {
    for (const [reason, ended] of [
        [REASON.SIGNAL_CLOSE, ["out-1"]], [REASON.DUPLICATE_IDENTITY, []], [REASON.ROOM_DELETED, []],
    ]) {
        const tab = await browser().tab()
        await tab.bus(join("out-1"))
        tab.rooms[0].emit("disconnected", reason)
        await flush()
        assert.deepEqual(tab.ended(), ended)
        assert.equal(tab.state.status, "idle")
    }
})

test("a caller who left while the call was being answered does not leave an empty call", async () => {
    const tab = await browser().tab()
    await tab.bus(ring("did-1-a"))
    await tab.phone.accept()
    tab.rooms[0].remoteParticipants.clear()
    tab.timers.find(({delay}) => delay === 5000).callback()
    await flush()
    assert.equal(tab.state.status, "idle")

    const other = await browser().tab()
    await other.bus(ring("did-1-b"))
    await other.phone.accept()
    await other.bus({action: "hangup", room_name: "did-1-b"})
    assert.equal(other.state.status, "idle")
})

test("closing the tab ends an active call but not a ringing one", async () => {
    const tab = await browser().tab()
    await tab.bus(ring("did-1-a"))
    tab.window.pagehide()
    assert.equal(tab.beacons.length, 0)
    await tab.phone.accept()
    tab.window.pagehide()
    const [[url, options]] = tab.beacons
    assert.match(url, /livekit_hangup_room$/)
    assert.equal(options.keepalive, true)
    assert.deepEqual(JSON.parse(options.body).params.args, ["did-1-a"])
})

test("a refused microphone keeps the real mute state", async () => {
    const tab = await browser().tab()
    await tab.bus(join("out-1"))
    const local = tab.rooms[0].localParticipant
    await tab.phone.toggleMute()
    assert.equal(tab.state.muted, true)
    local.setMicrophoneEnabled = async () => { throw new Error("denied") }
    await tab.phone.toggleMute()
    assert.equal(tab.state.muted, true)
    assert.deepEqual(tab.notices, ["denied"])
})

test("the icons use the font Odoo 20 loads", () => {
    for (const path of ["phone/phone.xml", "tray/tray.xml"]) {
        assert.doesNotMatch(read("components/phone/" + path), /\bfa-/)
    }
})
