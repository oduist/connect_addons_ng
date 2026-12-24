import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {runInNewContext} from 'node:vm'
import {PhoneLines} from '../static/src/components/phone/phone/lines.js'
import {syncHold, toggleHold} from '../static/src/components/phone/phone/hold.js'

// Exercise the Owl handlers without loading Odoo, the SDK or a media device.
const source = readFileSync(new URL('../static/src/components/phone/phone/phone.js', import.meta.url), 'utf8')
const Phone = runInNewContext(source.replace(/^import .*$/gm, '').replace('export class Phone', 'class Phone') + '\nPhone', {
    Component: class {}, user: {}, navigator: {onLine: true}, ConnectBrand: {}, Calls: {}, Contacts: {}, Favorites: {},
    syncHold, toggleHold, _t: text => text, ConfirmationDialog: {},
    forgetSupervision() {}, forgetRoom() {}, showLineQuality() {}, finishQuality() {}, closeBriefing() {},
    isCoachInvite: () => false,
})

function phone() {
    return Object.assign(Object.create(Phone.prototype), {
        state: {phoneNumber: '2025550100', country: 'US', health: {}},
        lines: new PhoneLines(), props: {token_data: {voiceCheck: true}},
        peers: {owner: true}, sipRegistered: true, status: {},
        destroyCallCounter() {}, createCallCounter() {}, bus: {trigger() {}}, _forgetConsultation() {},
    })
}

for (const method of ['_dialInput', '_callWithVoiceCheck']) {
    test(method + ' ignores a number normalized for the previous country', async () => {
        const p = phone()
        const actions = []
        p.orm = {call: async () => '+12025550100'}
        p.prepareCall = () => actions.push('dial')
        p.dialog = {add: () => actions.push('confirm')}
        const pending = p[method]()
        p.state.country = 'GB'
        await pending
        assert.deepEqual(actions, [])
        assert.equal(p.state.pendingNumber, false)
        await p[method]()
        assert.deepEqual(actions, [method === '_dialInput' ? 'dial' : 'confirm'])
    })
}

for (const muted of [false, true]) {
    test('ending the second call restores a background-resumed microphone, mute = ' + muted, () => {
        const p = phone()
        global.document = {getElementById: id => ({id})}
        const first = p.lines.attach({
            id: 1, options: {}, muteAudio() { this.muted = true }, unmuteAudio() { this.muted = false },
        })
        Object.assign(first, {accepted: true, held: true, micMuted: muted})
        p.lines.select(first)
        const second = p.lines.attach({id: 2, options: {}})
        p.lines.select(second)
        syncHold(p, first, false)
        assert.ok(first.audio.muted && first.call.muted)
        p._finishLine(second)
        assert.equal(p.session, first)
        assert.equal(first.audio.muted, false)
        assert.equal(p.state.isMicrophoneMute, muted)
        assert.equal(first.call.muted, muted)
    })
}

test('second line directory failures warn only for the current search', async () => {
    const p = phone()
    p.state.showSecondDial = true
    p.orm = {async call() { throw Error('offline') }}
    const warnings = []
    p.notification = {add: message => warnings.push(message)}
    const stale = p._searchSecond({target: {value: '1'}})
    await p._searchSecond({target: {value: '12'}})
    await stale
    assert.equal(warnings.length, 1)
    assert.equal(p.state.secondNumber, '12')
})

test('token renewal stops advertising registration while the old SDK disconnects', async () => {
    const p = phone()
    let release
    p.orm = {call: async () => ({token: 'local'})}
    p.userAgent = {disconnect: () => new Promise(resolve => { release = resolve })}
    let starts = 0
    p.initUserAgent = () => starts++
    const pending = p.updateToken(true)
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(p.userAgent, null)
    assert.equal(p.sipRegistered, false)
    p.peers.owner = false
    release()
    await pending
    assert.equal(starts, 0)
    assert.equal(p.state.health.retrying, false)
})

test('changing country during voice approval or ticket issuance cancels dialing', async () => {
    const p = phone()
    let confirm, tickets = 0, calls = 0
    p.dialog = {add: (_, dialog) => { confirm = dialog.confirm }}
    p.orm = {call: async (_, method) => {
        if (method === 'telnyx_normal_number') return '+12025550100'
        tickets++
        return 'local'
    }}
    p.makeCall = () => calls++
    await p._callWithVoiceCheck()
    p.state.country = 'GB'
    await confirm()
    assert.equal(tickets, 0)
    p.state.country = 'US'
    await p._callWithVoiceCheck()
    const pending = confirm()
    p.state.country = 'GB'
    await pending
    assert.equal(tickets, 1)
    assert.equal(calls, 0)
})

test('a call arriving during a token refresh keeps its registered client', async () => {
    const p = phone()
    const old = {disconnect() { throw Error('active client disconnected') }}
    p.userAgent = old
    p.token = 'current'
    let requests = 0, restarts = 0
    p.orm = {call: async () => { requests++; return {token: 'replacement'} }}
    p.initUserAgent = () => restarts++
    const pending = p.updateToken(true)
    const concurrent = p.updateToken(true)
    p.lines.active = {incoming: true}
    await Promise.all([pending, concurrent])
    assert.equal(requests, 1)
    assert.equal(restarts, 0)
    assert.equal(p.token, 'current')
    assert.equal(p.userAgent, old)
    assert.equal(p.sipRegistered, true)
    assert.equal(p.state.health.retrying, false)
})

test('late caller lookup is scoped to the original live line', async () => {
    const p = phone()
    const first = {number: '101'}
    const second = {number: '102'}
    p.lines.active = first
    p.orm = {call: async () => ({partner: {id: 42, name: 'Customer'}})}
    const pending = p._resolveCaller(first)
    p.lines.active = second
    p.state.callerId = {phoneNumber: second.number}
    await pending
    assert.equal(first.callerId.partnerId, 42)
    assert.equal(p.state.callerId.phoneNumber, second.number)
    const ending = p._resolveCaller(second)
    second.ended = true
    await ending
    assert.equal(second.callerId, undefined)
    assert.equal(p.state.callerId.phoneNumber, second.number)
})

test('a previous consultation cannot enable transfer for its replacement', async () => {
    const p = phone()
    const pair = {payload: {code: 'first'}}
    p.consultation = pair
    p.state.canComplete = false
    p.orm = {call: async () => 'ready'}
    const pending = p._watchConsultation(pair)
    p.consultation = {payload: {code: 'second'}}
    await pending
    assert.equal(p.state.canComplete, false)
    await p._watchConsultation(p.consultation)
    assert.equal(p.state.canComplete, true)
})

test('ending a remote call only sends commands for the current employee', () => {
    const p = phone()
    const sent = []
    p.peers.command = action => sent.push(action)
    p.state.remote = {mine: false}
    p._onClickEndCall()
    assert.equal(p.state.isDisplay, true)
    assert.deepEqual(sent, [])
    p.state.remote.mine = true
    p._onClickEndCall()
    assert.deepEqual(sent, ['end'])
})
