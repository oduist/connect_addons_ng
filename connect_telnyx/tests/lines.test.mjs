import test from 'node:test'
import assert from 'node:assert/strict'
import {contactNumber, microphoneConstraints, PhoneLines} from '../static/src/components/phone/phone/lines.js'
import {syncHold, toggleHold, withHeldLine} from '../static/src/components/phone/phone/hold.js'

test('active call actions use numbers and extensions even when the directory is offline', () => {
    for (const phone of ['+12025550180', '+1 (202) 555-0180', '8250']) {
        assert.equal(contactNumber(phone), phone)
    }
    for (const label of ['Website visitor', 'Anonymous', 'sip:guest@example.org', '*42', '', undefined]) {
        assert.equal(contactNumber(label), '')
    }
})

test('microphone filter is a preference on both call directions and preserves the selected device', async () => {
    const audio = {deviceId: {exact: 'desk'}, echoCancellation: true}
    assert.equal(microphoneConstraints(), true)
    assert.equal(microphoneConstraints('unknown', audio), audio)
    assert.equal(microphoneConstraints('on', false), false)
    assert.deepEqual(microphoneConstraints('off'), {noiseSuppression: {ideal: false}})
    const phone = setup()
    const line = phone.session
    line.call.options.audio = audio
    line.call.answer = () => line.call.options.audio
    assert.equal(await line.accept(null), audio)
    assert.deepEqual(await line.accept(null, 'on'), {...audio, noiseSuppression: {ideal: true}})
    assert.equal(audio.noiseSuppression, undefined)
})

function setup() {
    const audio = new Map()
    global.document = {getElementById(id) {
        if (!audio.has(id)) audio.set(id, {id})
        return audio.get(id)
    }}
    const lines = new PhoneLines()
    const first = lines.attach(call(1), '1001')
    lines.select(first)
    first.accepted = true
    return {
        lines, get session() { return lines.active },
        state: {inCall: true, isMicrophoneMute: false, isHeld: false},
        notifyHoldError() { this.failed = true },
    }
}

function call(id) {
    return {
        id, options: {}, remoteStream: {id}, state: 'active',
        muteAudio() { this.muted = true }, unmuteAudio() { this.muted = false },
        async hold() { this.state = 'held'; return true },
        async unhold() { this.state = 'active'; return true },
    }
}

test('isolate media and refuse a third call', async () => {
    const p = setup()
    const first = p.session
    const next = p.lines.attach(call(2), '1002')
    assert.notEqual(first.audio, next.audio)
    assert.equal(p.lines.select(next), false)
    assert.equal(p.lines.attach(call(3)), undefined)
    await withHeldLine(p, () => p.lines.select(next))
    assert.equal(p.session, next)
    assert.ok(first.held && first.call.muted && first.audio.muted)
    next.accepted = true
    syncHold(p, next, false)
    assert.equal(next.audio.srcObject, next.call.remoteStream)
    assert.equal(next.audio.muted, false)
    syncHold(p, first, false)
    assert.ok(first.call.muted && first.audio.muted)
    assert.ok(!next.call.muted)
    assert.equal(p.lines.remove(first), true)
    assert.equal(p.lines.remove(first), false)
    assert.equal(p.session, next)
    assert.equal(first.audio.srcObject, null)
})

test('waiting caller cancels during hold and the original mute survives', async () => {
    const p = setup()
    p.state.isMicrophoneMute = true
    const next = p.lines.attach(call(2), '1002')
    await withHeldLine(p, () => {
        p.lines.remove(next)
        assert.equal(p.lines.select(next), false)
    })
    assert.equal(p.lines.other, undefined)
    assert.ok(!p.session.held && p.session.call.muted && !p.session.audio.muted)
    assert.equal(p.state.switchPending, false)
})

test('failed hold blocks the second call and failed dial restores the first one', async () => {
    const p = setup()
    const hold = p.session.call.hold
    p.session.call.hold = async () => false
    await withHeldLine(p, () => assert.fail('new call attempted'))
    assert.ok(p.failed && !p.state.isHeld)
    p.session.call.hold = hold
    await assert.rejects(withHeldLine(p, () => { throw Error('unavailable') }))
    assert.equal(p.state.isHeld, false)
    await toggleHold(p)
    await withHeldLine(p, () => {})
    assert.equal(p.state.isHeld, true)
})

test('a late hold cannot trigger a new call after the caller hangs up', async () => {
    const p = setup()
    let finish
    p.session.call.hold = () => new Promise(resolve => { finish = resolve })
    const pending = withHeldLine(p, () => assert.fail('dialled after hangup'))
    await withHeldLine(p, () => assert.fail('parallel dial'))
    p.lines.remove(p.session)
    finish(true)
    await pending
    assert.equal(p.session, null)
    assert.equal(p.state.switchPending, false)
})

test('answer a separate inbound dialog while preserving duplicate detection', async () => {
    const p = setup()
    const first = p.session
    const next = p.lines.attach(call(2), '1002')
    const client = {}
    const competing = call(3)
    for (const line of [first, next]) {
        Object.assign(line.call, {direction: 'inbound', session: client,
                                  telnyxIDs: {telnyxSessionId: 'session' + line.call.id}})
    }
    const original = () => [first.call, next.call, competing]
    next.call._getSessionInboundAnswerCalls = original
    next.call.answer = () => {
        assert.deepEqual(next.call._getSessionInboundAnswerCalls(), [next.call, competing])
        return true
    }
    await assert.rejects(next.accept(first))
    await toggleHold(p)
    assert.equal(await next.accept(first), true)
    assert.equal(next.call._getSessionInboundAnswerCalls, original)
    next.call.answer = () => { throw Error('microphone') }
    await assert.rejects(next.accept(first), /microphone/)
    assert.equal(next.call._getSessionInboundAnswerCalls, original)
    next.call.telnyxIDs = first.call.telnyxIDs
    await assert.rejects(next.accept(first), /distinguish/)
})
