import test from 'node:test'
import assert from 'node:assert/strict'
import {briefingKey, showBriefing, closeBriefing} from '../static/src/components/phone/phone/briefing.js'

const reference = 'A'.repeat(32)
const session = 'session-A1'
const turns = [{role: 'user', text: 'Bike repair'}]
function setup() {
    return {session: {incoming: true, accepted: true, headers: new Map([['Odoo-Brief', reference]]),
                      call: {telnyxIDs: {telnyxSessionId: session}}},
            state: {}, orm: {async call(model, method, args) {
                assert.deepEqual([model, method, args], ['connect.call', 'telnyx_read_briefing', [reference, session]])
                return turns
            }}}
}

test('briefing requires an accepted incoming line with both provider identifiers', async () => {
    const phone = setup()
    for (const change of [{incoming: false}, {accepted: false}, {ended: true}, {headers: new Map()}, {call: {}}]) {
        assert.equal(briefingKey({...phone.session, ...change}), null)
    }
    await showBriefing(phone)
    assert.deepEqual(phone.state.briefing.lines, turns)
    closeBriefing(phone)
    assert.equal(phone.state.briefing, null)
})

test('switches, call end and explicit close discard pending text', async () => {
    for (const invalidate of [p => { p.session = setup().session }, p => { p.session.ended = true },
                              p => { p.session.headers.clear() }, closeBriefing]) {
        const phone = setup()
        const result = showBriefing(phone)
        invalidate(phone)
        await result
        assert.equal(phone.state.briefing, null)
    }
})

test('practice previews use only local sample dialogue', async () => {
    const phone = setup()
    phone.practice = true
    let calls = 0
    phone.orm.call = () => { calls++ }
    phone.session.headers.clear()
    await showBriefing(phone, turns)
    assert.deepEqual(phone.state.briefing.lines, turns)
    assert.equal(calls, 0)
    closeBriefing(phone)
})
