import test from 'node:test'
import assert from 'node:assert/strict'
import {checkSupervision, coachReference, forgetSupervision, respondToSupervision} from '../static/src/components/phone/phone/supervision.js'

function setup() {
    const calls = []
    const notice = {id: 42, mode: 'whisper', state: 'asking'}
    const line = {sid: 'v3:phone', headers: new Map(), incoming: true, accepted: true}
    const phone = {
        session: line, state: {}, _disconnect(leg) { leg.ended = true },
        orm: {async call(model, method, args) {
            calls.push([model, method, args])
            return method === 'supervision_notice' ? notice : false
        }},
    }
    return {calls, phone, notice, line}
}

test('only an explicit decision on the active phone can accept the named mode', async () => {
    const {calls, phone, notice, line} = setup()
    await checkSupervision(phone, line)
    assert.equal(phone.state.assistance.id, 42)
    assert.equal(calls.length, 1)
    line.held = true
    await respondToSupervision(phone, 'allow')
    line.held = false
    assert.equal(calls.length, 1)
    const result = respondToSupervision(phone, 'allow')
    await respondToSupervision(phone, 'allow')
    notice.state = 'joining'
    await result
    assert.deepEqual(calls[1], ['connect.telnyx.supervision', 'answer_supervision', [42, 'v3:phone', 'whisper', true]])
    assert.equal(calls.filter(c => c[1] === 'answer_supervision').length, 1)
    forgetSupervision(phone, line)
    assert.deepEqual(calls.at(-1), ['connect.telnyx.supervision', 'stop_supervision', [42]])
})

test('the SIP hint alone cannot make the phone disconnect or authorize audio', async () => {
    const {calls, phone, line} = setup()
    line.headers.set('Connect-Coach', 'fake')
    assert.equal(coachReference(line), null)
    line.headers.set('Connect-Coach', 'a'.repeat(32))
    await checkSupervision(phone, line)
    assert.equal(calls[0][1], 'supervisor_line')
    assert.equal(line.ended, undefined)
    phone.orm.call = async () => ({state: 'active', id: 8, mode: 'monitor'})
    await checkSupervision(phone, line)
    assert.equal(phone.state.assistance.host, true)
    phone.orm.call = async () => false
    await checkSupervision(phone, line)
    assert.equal(line.ended, true)
})

test('delayed notifications cannot leak to a different or completed browser line', async () => {
    const {phone, line} = setup()
    const result = checkSupervision(phone, line)
    phone.session = {sid: 'another'}
    await result
    assert.equal(phone.state.assistance, undefined)
    const second = checkSupervision(phone, line)
    forgetSupervision(phone, line)
    line.ended = true
    await second
    assert.equal(line.assistance, null)
})

test('a failed decision is not submitted again when checking the current state', async () => {
    const {calls, phone, line} = setup()
    await checkSupervision(phone, line)
    phone.orm.call = async (_, method) => {
        calls.push([method])
        throw Error('unconfirmed')
    }
    let warnings = 0
    phone.supervisionUnconfirmed = () => ++warnings
    await respondToSupervision(phone, 'decline')
    assert.equal(warnings, 1)
    assert.equal(phone.state.assistance.stale, true)
    assert.equal(calls.filter(c => c[0] === 'answer_supervision').length, 1)
    line.ended = true
    forgetSupervision(phone, line)
})
