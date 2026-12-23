import test from "node:test"
import assert from "node:assert/strict"
import { EventEmitter } from "node:events"
import { listenForVoiceNotes } from "../static/src/components/phone/phone/voice_notes.js"

function setup() {
    const call = new EventEmitter()
    const seen = []
    const sent = []
    call.sendMessage = message => {
        sent.push(message)
        return "event-" + sent.length
    }
    const stop = listenForVoiceNotes(call, {
        add(text, options) {
            const row = { text, ...options }
            seen.push(row)
            return () => { row.closed = true }
        },
    })
    return { call, seen, sent, stop }
}

const note = {
    messageType: "user-defined-message", contentType: "application/json",
    content: { type: "connect.note", id: "a".repeat(32), text: "<em>Private</em>" },
}

test("plain text, deduplicated clicks, matching acknowledgement and cleanup", () => {
    const { call, seen, sent, stop } = setup()
    call.emit("messageReceived", note)
    call.emit("messageReceived", note)
    assert.equal(seen.length, 1)
    assert.equal(seen[0].text, note.content.text)
    seen[0].buttons[0].onClick()
    seen[0].buttons[0].onClick()
    assert.equal(sent.length, 1)
    assert.deepEqual(sent[0].content, { type: "connect.note.ack", id: note.content.id })
    call.emit("messageSent", { voiceEventSid: "other" })
    assert.equal(seen[0].closed, undefined)
    call.emit("messageSent", { voiceEventSid: "event-1" })
    assert.ok(seen[0].closed)
    stop()
    assert.equal(call.listenerCount("messageReceived"), 0)
    assert.equal(call.listenerCount("messageSent"), 0)
})

test("ignore invalid messages, stale controls and a disconnected phone", () => {
    const { call, seen, sent, stop } = setup()
    for (const bad of [null, {}, "bad json", { ...note.content, type: "connect.command" },
                       { ...note.content, text: "é".repeat(257) }]) {
        call.emit("messageReceived", { ...note, content: bad })
    }
    assert.equal(seen.length, 0)
    call.emit("messageReceived", { ...note, content: JSON.stringify(note.content) })
    call.emit("messageReceived", { ...note, content: { ...note.content, id: "b".repeat(32) } })
    assert.ok(seen[0].closed)
    seen[0].buttons[0].onClick()
    stop()
    seen[1].buttons[0].onClick()
    assert.ok(seen[1].closed)
    assert.equal(sent.length, 0)
})
