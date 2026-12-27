import test from 'node:test'
import assert from 'node:assert/strict'
import {beginCheck} from '../static/src/components/phone/contacts/verification.js'

function fixture() {
    let done
    const calls = []
    const pending = new Promise(resolve => { done = resolve })
    const card = {
        state: {working: false, check: null},
        channelNames: {call: 'Voice call', whatsapp: 'WhatsApp'},
        verificationOrm: {call(model, method, args) {
            calls.push([model, method, args])
            return method === 'telnyx_begin_verification' ? pending : true
        }},
    }
    return {card, calls, done, begin: channel => beginCheck(card, 15, {key: 'crm', label: 'CRM'}, 23, channel)}
}

test('a late verification is canceled when the phone card closed during dispatch', async () => {
    const {card, calls, done, begin} = fixture()
    const issued = begin('call')
    card.closed = true
    done({reference: 'QA-REFERENCE'})
    await issued
    assert.deepEqual(calls, [
        ['connect.user', 'telnyx_begin_verification', [15, 'crm', 23, true, 'call']],
        ['connect.user', 'telnyx_cancel_verification', ['QA-REFERENCE']],
    ])
    assert.equal(card.state.check, null)
})

test('duplicate confirmation cannot switch channel or send another request', async () => {
    const {card, calls, done, begin} = fixture()
    const issued = begin('whatsapp')
    await begin('call')
    done({reference: 'QA-REFERENCE'})
    await issued
    await begin('call')
    assert.equal(card.state.working, false)
    assert.equal(card.state.check.method, 'WhatsApp')
    assert.equal(calls.length, 1)
    assert.equal(calls[0][2][4], 'whatsapp')
})
