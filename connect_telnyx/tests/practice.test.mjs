import test from 'node:test'
import assert from 'node:assert/strict'
import {PracticePhone} from '../static/src/components/phone/phone/practice.js'

test('practice uses the same line transitions without a network or microphone', async () => {
    const events = []
    const phone = new PracticePhone(({call}) => events.push(call.state))
    const line = phone.incoming()
    assert.equal(line.direction, 'inbound')
    await line.answer()
    line.muteAudio()
    assert.equal(line.muted, true)
    assert.equal(await line.hold(), true)
    assert.equal(await line.unhold(), true)
    line.hangup()
    line.hangup()
    assert.equal(await line.answer(), false)
    assert.deepEqual(events, ['ringing', 'active', 'held', 'active', 'hangup'])
    assert.equal(phone.calls.size, 0)
})

test('ending a practice call cancels its pending answer without affecting the other line', async () => {
    const events = []
    const phone = new PracticePhone(({call}) => events.push([call.id, call.state]))
    const first = phone.newCall({destinationNumber: '1001'})
    const second = phone.newCall({destinationNumber: '1002'})
    first.hangup()
    await new Promise(resolve => setTimeout(resolve, 750))
    assert.deepEqual(events, [[first.id, 'hangup'], [second.id, 'active']])
    phone.disconnect()
    assert.equal(phone.calls.size, 0)
})
