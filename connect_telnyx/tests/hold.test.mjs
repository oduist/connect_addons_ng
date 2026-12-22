import test from 'node:test'
import assert from 'node:assert/strict'
import {toggleHold, syncHold} from '../static/src/components/phone/phone/hold.js'

function phone(muted = false) {
    const call = {hold: async () => true, unhold: async () => true, state: 'active'}
    return {
        session: {accepted: true, call, mute(flag) { this.muted = flag }},
        state: {inCall: true, isMicrophoneMute: muted, isHeld: false},
        notifyHoldError() { this.failed = true },
    }
}

for (const muted of [true, false]) {
    test('resume restores microphone mute = ' + muted, async () => {
        const p = phone(muted)
        await toggleHold(p)
        assert.ok(p.session.muted && p.state.isHeld)
        await toggleHold(p)
        assert.equal(p.session.muted, muted)
        assert.equal(p.state.isHeld, false)
    })
}

test('failed hold releases pending flag and restores microphone', async () => {
    const p = phone()
    p.session.call.hold = async () => false
    await toggleHold(p)
    assert.ok(p.failed)
    assert.equal(p.session.muted, false)
    assert.equal(p.state.holdPending, false)
})

test('double click and stale result cannot affect next session', async () => {
    const p = phone()
    const old = p.session
    let count = 0, finish
    old.call.hold = () => new Promise(resolve => { count++; finish = resolve })
    const pending = toggleHold(p)
    await toggleHold(p)
    assert.equal(count, 1)
    p.session = phone().session
    syncHold(p, old, true)
    finish(true)
    await pending
    assert.equal(p.state.isHeld, false)
    assert.equal(p.session.muted, undefined)
})
