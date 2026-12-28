import test from "node:test"
import assert from "node:assert/strict"
import {readFileSync} from "node:fs"
import {EventEmitter} from "node:events"
import {runInNewContext} from "node:vm"

const source = readFileSync(new URL("../static/src/meet/meet.js", import.meta.url), "utf8")
const flush = () => new Promise((resolve) => setTimeout(resolve, 5))

class Node {
    constructor() { this.children = []; this.dataset = {}; this.text = ""; this.classList = {add() {}} }
    set className(value) { this.cls = value }
    set innerHTML(value) { this.children = [] }
    set textContent(value) { this.text = value }
    get textContent() { return this.text + this.children.map((c) => c.textContent).join("|") }
    appendChild(node) { node.parent = this; this.children.push(node) }
    remove() { this.parent.children = this.parent.children.filter((c) => c !== this) }
    addEventListener() {}
    focus() {}
    all() { return [this, ...this.children.flatMap((c) => c.all())] }
}

async function join({failure, devices = true, others = []} = {}) {
    const root = new Node()
    root.dataset = {guestToken: "guest", roomTitle: "Demo"}
    let room
    class Room extends EventEmitter {
        constructor() {
            super()
            room = this
            this.remoteParticipants = new Map(others.map((name) => [name, {identity: name, name}]))
            const local = this.localParticipant = {
                identity: "me", name: "Me", isMicrophoneEnabled: false, isCameraEnabled: false,
                async setMicrophoneEnabled(on) { if (!devices) throw new Error("denied"); local.isMicrophoneEnabled = on },
                async setCameraEnabled() { throw new Error("no camera") },
                async enableCameraAndMicrophone() { throw new Error("no camera") },
            }
        }
        async connect() {
            if (failure) { this.emit("Disconnected"); throw new Error(failure) }
        }
        async disconnect() { this.emit("Disconnected") }
    }
    runInNewContext(source, {
        document: {
            readyState: "complete", createElement: () => new Node(),
            getElementById: (id) => id === "lk-meet" ? root : root.all().find((n) => n.id === id) || null,
        },
        LivekitClient: {Room, RoomEvent: new Proxy({}, {get: (target, name) => name})},
        fetch: async () => ({ok: true, json: async () => ({ws_url: "wss://x", token: "t"})}),
        encodeURIComponent, console: {error() {}},
    })
    const button = (cls) => root.all().filter((n) => n.cls?.startsWith(cls))
    root.all().find((n) => n.cls?.includes("lk-name")).value = "Me"
    button("lk-btn")[0].onclick()
    await flush()
    return {root, room, buttons: () => button("lk-btn")}
}

test("people already in the meeting are shown without camera or microphone", async () => {
    const {root} = await join({others: ["Alice", "Bob"]})
    assert.match(root.textContent, /Alice.*Bob/)
})

test("control labels follow the devices", async () => {
    const audioOnly = await join()
    assert.deepEqual(audioOnly.buttons().map((b) => b.text), ["Mute", "Camera On", "Leave"])
    await audioOnly.buttons()[0].onclick()
    await audioOnly.buttons()[1].onclick()
    assert.deepEqual(audioOnly.buttons().map((b) => b.text), ["Unmute", "Camera On", "Leave"])
    const silent = await join({devices: false})
    assert.equal(silent.buttons()[0].text, "Unmute")
})

test("a full reconnect does not duplicate the own camera", async () => {
    const {root, room} = await join()
    const attached = []
    const track = {
        kind: "video",
        attach() { const node = new Node(); node.cls = "video"; attached.push(node); return node },
        detach() { return attached.splice(0) },
    }
    room.emit("LocalTrackPublished", {track}, room.localParticipant)
    room.emit("LocalTrackPublished", {track}, room.localParticipant)
    assert.equal(root.all().filter((n) => n.cls === "video").length, 1)
})

test("the page tells apart a closed meeting, leaving and a failed connection", async () => {
    const closed = await join()
    closed.room.emit("Disconnected")
    assert.equal(closed.root.textContent, "Disconnected.")
    const left = await join()
    await left.buttons()[2].onclick()
    assert.equal(left.root.textContent, "You left the meeting.")
    const failed = await join({failure: "no route"})
    assert.equal(failed.root.textContent, "Connection failed: no route")
})
