import test from "node:test"
import assert from "node:assert/strict"
import {watchRecording, setRecording} from "../static/src/components/phone/phone/recording.js"

function phone(incoming = true) {
    const capture = {state: "off", supported: true, revision: 3}
    return {
        session: {accepted: true, incoming, sid: "leg-a", call: {id: "uuid-a"}, capture},
        state: {capture}, _showLines() {}, orm: {},
    }
}

test("duplicate click and late recording start on a held line", async () => {
    const p = phone(), line = p.session
    let finish, count = 0
    p.orm.call = async (model, method, [payload]) => {
        count++
        assert.equal(method, "start_softphone_recording")
        assert.deepEqual(payload, {provider: "telnyx", channel_sid: "leg-a", revision: 3})
        return new Promise(resolve => {finish = resolve})
    }
    const starting = setRecording(p, true)
    assert.equal(p.state.capture.state, "starting")
    await setRecording(p, true)
    assert.equal(count, 1)
    p.session = {accepted: true, sid: "leg-b"}
    p.state.capture = null
    finish({state: "on", supported: true, revision: 4})
    await starting
    clearTimeout(line.captureTimer)
    assert.equal(line.capture.state, "on")
    assert.equal(p.state.capture, null)
})

test("outbound recording keyed by SDK UUID and stopped while held", async () => {
    const p = phone(false)
    p.state.isHeld = true
    let count = 0
    p.orm.call = async (model, method, [payload]) => {
        count++
        assert.deepEqual(payload, {provider: "telnyx", rtc_id: "uuid-a", revision: 3})
        assert.equal(method, "stop_softphone_recording")
        return {state: "off", supported: true, revision: 4}
    }
    await setRecording(p, true)
    assert.equal(count, 0)
    p.session.capture.state = "on"
    await setRecording(p, false)
    assert.equal(count, 1)
    assert.equal(p.state.capture.state, "off")
})

test("late state read cannot undo a start or revive an ended line", async () => {
    const p = phone()
    let finish
    p.orm.call = () => new Promise(resolve => {finish = resolve})
    const first = watchRecording(p, p.session)
    p.state.capture = p.session.capture = {state: "on"}
    finish({state: "off"})
    await first
    assert.equal(p.state.capture.state, "on")
    const second = watchRecording(p, p.session)
    p.session.ended = true
    finish({state: "off"})
    await second
    assert.equal(p.state.capture.state, "on")
})

test("an unfinished recording change is checked again", async t => {
    t.mock.timers.enable({apis: ["setTimeout"]})
    const p = phone()
    const methods = []
    p.orm.call = async (model, method) => {
        methods.push(method)
        return {state: methods.length === 1 ? "starting" : "off", supported: true, revision: 4}
    }
    await setRecording(p, true)
    t.mock.timers.tick(1500)
    await new Promise(resolve => setImmediate(resolve))
    assert.deepEqual(methods, ["start_softphone_recording", "get_softphone_recording_state"])
    assert.equal(p.state.capture.state, "off")
})

test("a slow recording change is watched until Odoo confirms it", async t => {
    t.mock.timers.enable({apis: ["setTimeout"]})
    const p = phone()
    p.session.capture = p.state.capture = {state: "starting", supported: true, revision: 4}
    let state = "starting", reads = 0
    p.orm.call = async () => {
        reads++
        return {state, supported: true, revision: 4}
    }
    await watchRecording(p, p.session, 5)
    state = "on"
    t.mock.timers.tick(12000)
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(reads, 2)
    assert.equal(p.state.capture.state, "on")
    clearTimeout(p.session.captureTimer)
})

test("no recording RPC for a practice phone", async () => {
    const p = phone()
    p.practice = true
    let calls = 0
    p.orm.call = () => calls++
    await watchRecording(p, p.session)
    await setRecording(p, true)
    assert.equal(calls, 0)
})

test("early SIP answer does not allow recording until the remote phone answers", async () => {
    const p = phone(false)
    let calls = 0
    p.orm.call = async (model, method) => {
        assert.equal(method, "get_softphone_recording_state")
        calls++
        return calls === 1 ? {state: "waiting", supported: false} :
            {state: "off", supported: true, revision: 0}
    }
    await watchRecording(p, p.session)
    assert.equal(p.state.capture.state, "waiting")
    await setRecording(p, true)
    assert.equal(calls, 1)
    await watchRecording(p, p.session, 6)
    assert.equal(p.state.capture.supported, true)
})

test("voice checks wait on their own WebRTC line and never start a recording", async () => {
    const p = phone(false), line = p.session
    line.voiceRequested = true
    let response = "pending"
    p.orm.call = async (model, method, [payload]) => {
        assert.equal(method, "get_softphone_recording_state")
        assert.equal(payload.rtc_id, "uuid-a")
        return {state: "off", supported: true, voice: response}
    }
    await watchRecording(p, line, 7)
    assert.equal(p.state.capture.voice, "pending")
    clearTimeout(line.captureTimer)
    p.session = {accepted: true, incoming: true}
    p.state.capture = {state: "off"}
    response = "fake"
    await watchRecording(p, line, 8)
    assert.equal(line.capture.voice, "fake")
    assert.equal(p.state.capture.voice, undefined)
    assert.equal(p.state.capture.state, "off")
})

test("normal calls stay quiet and missing voice markers are inconclusive", async () => {
    const p = phone(false), line = p.session
    p.orm.call = async () => ({state: "off", supported: true})
    await watchRecording(p, line, 7)
    assert.equal(p.state.capture.voice, undefined)
    line.voiceRequested = true
    await watchRecording(p, line, 7)
    assert.equal(p.state.capture.voice, "missing")
    line.ended = true
    p.orm.call = async () => assert.fail("no events for an ended call")
    await watchRecording(p, line, 8)
})

test("pending analysis survives a manual stop and becomes inconclusive on status failure", async () => {
    const p = phone(false), line = p.session
    line.voiceRequested = true
    line.capture.state = "on"
    line.capture.voice = "pending"
    p.orm.call = async () => ({state: "off", supported: true, revision: 4, voice: "pending"})
    await setRecording(p, false)
    assert.ok(line.captureTimer)
    clearTimeout(line.captureTimer)
    p.orm.call = async () => { throw Error("offline") }
    await watchRecording(p, line, 7)
    assert.equal(p.state.capture.voice, "missing")
    assert.equal(p.state.capture.state, "off")
    p.orm.call = async () => ({state: "off", supported: true, revision: 4, voice: "pending"})
    await watchRecording(p, line, 75)
    assert.equal(p.state.capture.voice, "missing")
})

test("a network interruption on a held recording keeps polling that line until completion", async () => {
    const p = phone(), line = p.session
    line.held = true
    line.capture.state = "on"
    p.session = {accepted: true, sid: "leg-b"}
    p.state.capture = {state: "off", revision: 9}
    const requests = []
    p.orm.call = async (_, method, [payload]) => {
        requests.push([method, payload.channel_sid])
        if (requests.length === 1) throw Error("offline")
        return {state: "off", revision: 4, supported: true}
    }
    await watchRecording(p, line, 6)
    assert.ok(line.captureTimer)
    await watchRecording(p, line, 7)
    assert.equal(line.capture.state, "off")
    assert.equal(p.state.capture.revision, 9)
    assert.deepEqual(requests, Array(2).fill(["get_softphone_recording_state", "leg-a"]))
})

test("a delayed channel match restores recording controls without another active event", async t => {
    t.mock.timers.enable({apis: ["setTimeout"]})
    for (const state of ["off", "automatic"]) {
        const p = phone(false), line = p.session
        p.state.capture = line.capture = null
        let count = 0
        p.orm.call = async (_, method, [payload]) => {
            assert.equal(method, "get_softphone_recording_state")
            assert.equal(payload.rtc_id, "uuid-a")
            return ++count <= 6 ? {state: "unavailable"} : {state, supported: state === "off"}
        }
        await watchRecording(p, line)
        for (let i = 0; i < 6; i++) {
            t.mock.timers.tick(20000)
            await Promise.resolve()
        }
        assert.equal(count, 7)
        assert.equal(p.state.capture.state, state)
        assert.equal(p.state.capture.supported, state === "off")
        line.ended = true
        t.mock.timers.tick(30000)
        await Promise.resolve()
        assert.equal(count, 7)
    }
})

test("automatic recording stays observable after the short polling window", async () => {
    for (const state of ["on", "error"]) {
        const p = phone()
        let count = 0
        p.orm.call = async () => ({state: ++count <= 6 ? "automatic" : state})
        for (let attempt = 0; attempt < 7; attempt++) {
            p.session.captureTimer = null
            await watchRecording(p, p.session, attempt)
            if (attempt < 6) assert.ok(p.session.captureTimer)
            clearTimeout(p.session.captureTimer)
        }
        assert.equal(p.state.capture.state, state)
        p.session.ended = true
        await watchRecording(p, p.session, 7)
        assert.equal(count, 7)
    }
})
