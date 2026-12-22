import test from 'node:test'
import assert from 'node:assert/strict'
import {briefingKey, showBriefing, closeBriefing, captionKey, showCaptions} from '../static/src/components/phone/phone/briefing.js'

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

function captionPhone() {
    const phone = setup()
    phone.session.sid = 'rtc:123'
    phone.session.headers = new Map([['Connect-captions', '1']])
    Object.assign(phone.state, {isDisplay: true, isDialingPanel: true})
    return phone
}

test('caption hints require a live answered inbound web phone', async () => {
    const phone = captionPhone()
    for (const change of [{incoming: false}, {accepted: false}, {ended: true}, {held: true},
                          {sid: false}, {headers: new Map([['Connect-Captions', '0']])}]) {
        assert.equal(captionKey({...phone.session, ...change}), null)
    }
    assert.equal(captionKey(phone.session), 'rtc:123')
    phone.practice = true
    await showCaptions(phone)
    assert.equal(phone.state.briefing, undefined)
})

test('only visible captions poll, clear on access loss and bound the display', async t => {
    t.mock.timers.enable({apis: ['setTimeout']})
    const phone = captionPhone()
    const requests = []
    phone.orm.call = async (...args) => {
        requests.push(args)
        return requests.length === 1 ? Array.from({length: 14}, (_, i) => String(i)) : false
    }
    await showCaptions(phone)
    assert.deepEqual(requests, [['connect.channel', 'telnyx_live_captions', ['rtc:123']]])
    assert.equal(phone.state.briefing.lines.length, 12)
    assert.equal(phone.state.briefing.lines[0], '13')
    t.mock.timers.tick(2000)
    await Promise.resolve()
    assert.equal(phone.state.briefing.unavailable, true)
    assert.deepEqual(phone.state.briefing.lines, [])
    t.mock.timers.tick(4000)
    assert.equal(phone.state.briefing, null)
    assert.equal(requests.length, 2)
})

test('captions cannot return to a stale, hidden, held or timed out phone', async t => {
    t.mock.timers.enable({apis: ['setTimeout']})
    for (const change of [p => { p.session.held = true }, p => { p.session = captionPhone().session },
        p => { p.session.sid = 'changed' }, p => { p.state.isDisplay = false },
        p => { p.state.isDialingPanel = false }, closeBriefing, () => t.mock.timers.tick(8000)]) {
        const phone = captionPhone()
        phone.orm.call = async () => ['private']
        const pending = showCaptions(phone)
        change(phone)
        await pending
        assert.equal(phone.state.briefing, null)
    }
})
