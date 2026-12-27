import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {runInNewContext} from 'node:vm'
import {PhoneLines, contactNumber, isDialNumber, microphoneConstraints, replaceMicrophone} from '../static/src/components/phone/phone/lines.js'
import {syncHold, toggleHold, withHeldLine} from '../static/src/components/phone/phone/hold.js'
import {respondToSupervision} from '../static/src/components/phone/phone/supervision.js'

const sprintf = (text, ...values) => text.replace(/%s/g, () => values.shift())

// Exercise the Owl handlers without loading Odoo, the SDK or a media device.
const source = readFileSync(new URL('../static/src/components/phone/phone/phone.js', import.meta.url), 'utf8')
const ringtone = {}
const session = {connect_telnyx_shortcuts: {call: true, whatsapp: true}}
const localStorage = {getItem(key) { return this[key] }, setItem(key, value) { this[key] = value }}
const Phone = runInNewContext(source.replace(/^import .*$/gm, '').replace('export class Phone', 'class Phone') + '\nPhone', {
    document: {hidden: true, getElementById: id => id === '_ringtone' && ringtone}, localStorage, window: {Notification: {permission: 'granted'}},
    Notification: class { close() { this.closed = true } },
    Component: class {}, connectSession: {}, navigator: {onLine: true}, ConnectBrand: {}, Calls: {}, Contacts: {}, Favorites: {},
    // Resolve timers at call time so a test can replace them.
    setTimeout: (...args) => setTimeout(...args), clearTimeout: id => clearTimeout(id), clearInterval, setFocus() {}, mobileDialer: () => false,
    chooseCallingDevice: dialog => dialog.pick(),
    contactNumber, isDialNumber, microphoneConstraints, replaceMicrophone, syncHold, toggleHold, withHeldLine, _t: text => text, sprintf, ConfirmationDialog: {}, NumberCard: {},
    forgetSupervision() {}, forgetRoom() {}, showLineQuality() {}, finishQuality() {}, closeBriefing() {},
    isCoachInvite: () => false, respondToSupervision,
})

function phone() {
    return Object.assign(Object.create(Phone.prototype), {
        state: {phoneNumber: '2025550100', country: 'US', health: {}},
        lines: new PhoneLines(), props: {token_data: {voiceCheck: true, scope: 'alice'}},
        peers: {owner: true}, sipRegistered: true, status: {},
        destroyCallCounter() {}, createCallCounter() {}, bus: {trigger() {}}, _forgetConsultation() {},
    })
}

test('voice checks are unavailable on first render and require a registered owner', () => {
    const p = phone()
    delete p.peers
    p.sipRegistered = false
    assert.equal(p.canCheckVoice, false)
    p.peers = {owner: true}
    assert.equal(p.canCheckVoice, false)
    p.sipRegistered = true
    assert.equal(p.canCheckVoice, true)
    p.peers.owner = false
    assert.equal(p.canCheckVoice, false)
})

test('another tab or popup updates ringing and desktop alerts without re-registering', () => {
    const p = phone()
    p.alertKey = 'connect_telnyx_alerts:demo:1'
    const client = p.userAgent = {}
    for (const enabled of [true, false]) {
        localStorage.setItem('connect_is_sound_mute', String(enabled))
        localStorage.setItem(p.alertKey, enabled ? '1' : '0')
        p._syncAlertSettings({key: 'connect_is_sound_mute', storageArea: localStorage})
        p._syncAlertSettings({key: p.alertKey, storageArea: localStorage})
        assert.equal(p.state.health.desktop, enabled)
        assert.equal(ringtone.muted, enabled)
        assert.equal(Boolean(client.ringtoneFile), !enabled)
        assert.equal(p.userAgent, client)
    }
})

test('a waiting line keeps its alert through active and hangup events from the first call', () => {
    global.document = {getElementById: id => ({id})}
    const p = phone()
    p.state.health.desktop = true
    p.state.inCall = true
    const call = {id: 1, options: {}, state: 'active', muteAudio() {}, unmuteAudio() {}}
    const first = p.lines.attach(call)
    first.accepted = true
    p.lines.select(first)
    const next = p.lines.attach({id: 2, options: {}, direction: 'inbound'})
    p._ringAlert(next)
    const alert = p.desktopAlert
    p._onTelnyxNotification({type: 'callUpdate', call})
    assert.ok(!alert.closed)
    call.state = 'hangup'
    p._onTelnyxNotification({type: 'callUpdate', call})
    assert.equal(p.session, next)
    assert.ok(!alert.closed)
    next.accepted = true
    Object.assign(next.call, {state: 'active', muteAudio() {}, unmuteAudio() {}})
    p._onTelnyxNotification({type: 'callUpdate', call: next.call})
    assert.ok(alert.closed)
})

test('a phone left unregistered by a network loss during a call recovers after hangup', async t => {
    t.mock.timers.enable({apis: ['setTimeout']})
    const p = phone()
    Object.assign(p, {userAgent: {}, tabs: {phone: 'phone'}, phoneInput: {el: {}}})
    let refreshed = 0
    p.updateToken = async () => { refreshed++ }
    await p.endCall()
    t.mock.timers.tick(6500)
    assert.equal(refreshed, 0)
    p.sipRegistered = false
    await p.endCall()
    assert.equal(refreshed, 0)
    t.mock.timers.tick(6500)
    assert.equal(refreshed, 1)
    // The SDK can reconnect during the grace period.
    await p.endCall()
    p.sipRegistered = true
    t.mock.timers.tick(6500)
    assert.equal(refreshed, 1)
})

test('losing Odoo during a token refresh retries, but a server error does not', async t => {
    t.mock.timers.enable({apis: ['setTimeout']})
    const p = phone()
    p.userAgent = {async disconnect() {}}
    let failure = Error('connection lost'), started = 0
    p.orm = {async call(model, method) {
        if (failure) throw failure
        return method === 'telnyx_phone_context' ? {scope: 'alice'} : {token: 'new', scope: 'alice'}
    }}
    p.initUserAgent = () => { started++ }
    await p.updateToken(true)
    assert.equal(p.state.health.status, 'error')
    failure = null
    t.mock.timers.tick(30000)
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(started, 1)
    failure = {data: {message: 'Access denied'}}
    await p.updateToken(true)
    failure = null
    t.mock.timers.tick(30000)
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(started, 1)
})

test('a second caller reopens the phone and updates the tray', () => {
    const p = phone()
    const events = []
    p.lines.active = {accepted: true, call: {}}
    p.lines.attach = () => ({headers: new Map()})
    p._ringAlert = p._showLines = p._resolveCaller = () => {}
    p.tabs = {phone: 'phone'}
    p.bus = {trigger: (name, detail) => events.push([name, detail.isDisplay, detail.inCall])}
    p._handleIncoming({hangup() { throw Error('rejected') }})
    assert.equal(p.state.isDisplay, true)
    assert.deepEqual(events, [['busTraySetState', true, true]])
})

test('one failed status read does not report an unfinished transfer', async t => {
    t.mock.timers.enable({apis: ['setTimeout']})
    const p = phone()
    const pair = {first: {held: true}, second: {held: false}, payload: {}}
    p.lines.active = pair.second
    p.consultation = pair
    p.state.canComplete = true
    const messages = []
    p.notifyError = message => messages.push(message)
    p.notification = {add: message => messages.push(message)}
    let reads = 0
    p.orm = {async call(model, method) {
        if (method !== 'telnyx_consultation_status') return true
        if (++reads === 1) throw Error('offline')
        return 'connected'
    }}
    const pending = p._completeConsultation()
    for (let i = 0; i < 2; i++) {
        await new Promise(resolve => setImmediate(resolve))
        t.mock.timers.tick(900)
    }
    await pending
    assert.equal(reads, 2)
    assert.deepEqual(messages, ['Transfer completed.'])
})

test('a second number accepts the same separators as Contacts', async () => {
    const p = phone()
    p.lines.active = {accepted: true, held: true, call: {}}
    Object.assign(p.state, {inCall: true, isHeld: true, showSecondDial: true, secondNumber: '+1.202.555.0123'})
    p.makeCall = ({phone}) => { p.dialed = phone }
    await p._dialSecond()
    assert.equal(p.dialed, '+12025550123')
})

test('mute and restore ringing without replacing the registered client', () => {
    const p = phone()
    const client = p.userAgent = {}
    p._onClickSoundMute()
    assert.equal(ringtone.muted, true)
    assert.equal(client.ringtoneFile, undefined)
    p._onClickSoundMute()
    assert.equal(ringtone.muted, false)
    assert.match(client.ringtoneFile, /incoming-call.mp3$/)
    assert.equal(p.userAgent, client)
})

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
    p.orm = {call: async (_, method) => method === 'telnyx_phone_context' ?
        {scope: 'alice'} : {token: 'local', scope: 'alice'}}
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
    p.orm = {call: (_, method) => {
        if (method === 'telnyx_phone_context') return {scope: 'alice'}
        requests++
        return {token: 'replacement', scope: 'alice'}
    }}
    p.initUserAgent = () => restarts++
    const pending = p.updateToken(true)
    const concurrent = p.updateToken(true)
    await Promise.resolve()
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
    p.mini = {}
    p.state.remote = {mine: false}
    p._onClickEndCall()
    assert.equal(p.state.isDisplay, true)
    assert.deepEqual(sent, [])
    p.state.remote.mine = true
    p._onClickEndCall()
    assert.deepEqual(sent, ['end'])
})

test('leaving the page never resumes a held line while disconnecting both calls', () => {
    const p = phone()
    global.document = {getElementById: id => ({id})}
    const events = []
    const attach = id => p.lines.attach({
        id, options: {}, muteAudio() {}, unhold() { events.push('resume') }, hangup() { events.push(id) },
    })
    const active = attach(1)
    p.lines.select(active)
    const held = attach(2)
    Object.assign(held, {accepted: true, held: true})
    p.lines.select(held)
    p.lines.select(active)
    p.state.inCall = true
    p.mini = p.peers = {close() {}}
    p.endCall = () => {}
    p._leavePhone()
    assert.deepEqual(events, [2, 1])
    assert.equal(p.lines.lines.size, 0)
})

test('an incoming call in another tab cancels an open device selection', async () => {
    const p = phone()
    const requests = []
    p.orm = {async call(_, method) { requests.push(method); return [] }}
    p.dialog = {pick() {
        p.state.remote = {incoming: true}
        p.state.isDisplay = true
        return {id: 'sip'}
    }}
    await p.prepareCall({phone: '123', choose: true})
    assert.deepEqual(requests, ['telnyx_call_methods'])
    assert.equal(p.state.isDisplay, true)
    assert.equal(p.choosingDevice, false)
})

test('device errors are reported and release the chooser without redialing', async () => {
    const p = phone()
    p.orm = {async call() { throw {data: {message: 'Unavailable'}} }}
    const errors = []
    p.notifyError = message => errors.push(message)
    await p.prepareCall({phone: '123', choose: true})
    assert.deepEqual(errors, ['Unavailable'])
    assert.equal(p.choosingDevice, false)
})

function component(path, name, globals = {}) {
    const source = readFileSync(new URL('../static/src/components/' + path + '.js', import.meta.url), 'utf8')
    return runInNewContext(source.replace(/^import .*$/gm, '').replace(/^export /gm, '') + '\n' + name, {
        Component: class {}, _t: text => text, sprintf, isDialNumber, ...globals,
        connectSession: session,
        registry: globals.registry || {category: () => ({get: () => globals.formPhoneField.component})},
        patch: (target, key, props) => globals.patch(target, props),
    })
}

test('a browser callback can dial a second line without consulting, transferring or hosting', async () => {
    global.document = {getElementById: id => ({id})}
    const p = phone()
    p.props.token_data.hostConference = true
    const line = p.lines.attach({
        id: 'root', direction: 'inbound', telnyxIDs: {telnyxCallControlId: 'v3:root'},
        options: {customHeaders: [{name: 'X-autoAnswer', value: 'yes'}]},
    })
    p.lines.select(line)
    Object.assign(line, {accepted: true, held: true})
    Object.assign(p.state, {showSecondDial: true, secondNumber: '102', isHeld: true, inCall: true})
    p._showLines()
    assert.equal(p.state.canForward, false)
    p._confirmConference()
    const dialed = []
    p.makeCall = ({phone}) => dialed.push(phone)
    await p._dialSecond()
    assert.deepEqual(dialed, ['102'])
    line.headers.delete('autoAnswer')
    p._showLines()
    assert.equal(p.state.canForward, true)
})

function tabHandlers(p) {
    const start = component('phone/phone/tab_controls', 'startPhoneTabs', {
        URL, location: {href: 'https://example.test'}, clearInterval,
        PhoneTabs: class {
            constructor(scope, handler) { this.handler = handler }
            start() {}
        },
    })
    return start(p).handler
}

test('remote dial preserves long extensions but rejects oversized international numbers', async () => {
    const p = phone()
    const handler = tabHandlers(p)
    const dialed = [], errors = []
    p.state.health.status = 'ready'
    p.peers.command = (command, number) => handler.control(command, number, 'peer')
    p.makeCall = ({phone}) => dialed.push(phone)
    p.notifyError = message => errors.push(message)
    p.orm = {call: async (model, method, [digits]) => digits}
    for (const digits of ['8'.repeat(16), '8'.repeat(18)]) {
        await p.prepareCall({phone: digits})
        await p.prepareCall({phone: '+' + digits})
        await handler.control('dial', '+' + digits, 'peer')
    }
    assert.deepEqual(dialed, ['8'.repeat(16), '8'.repeat(18)])
    assert.equal(errors.length, 2)
})

test('peer clears the normalized number when the audio tab ends a call', () => {
    const p = phone()
    p._health = () => {}
    p.phoneInput = {el: {value: '02079460001'}}
    p.state.phoneNumber = '02079460001'
    p.state.normalized = '+442079460001'
    const handler = tabHandlers(p)
    handler.received({line: {id: 'call'}, status: 'ready'}, false)
    handler.received({line: null, status: 'ready'}, false)
    assert.equal(p.phoneInput.el.value, '')
    assert.equal(p.state.phoneNumber, '')
    assert.equal(p.state.normalized, '')
})

test('replacing a waiting caller invalidates the snapshot used by remote switch', () => {
    let key = 0
    const start = component('phone/phone/tab_controls', 'startPhoneTabs', {
        URL, location: {href: 'https://example.test'}, crypto: {randomUUID: () => String(++key)},
        PhoneTabs: class {
            constructor(scope, handler) { this.handler = handler }
            start() {}
        },
    })
    const p = phone()
    p.lines.active = {number: '123'}
    const peer = start(p)
    p.lines.lines.set(2, {number: '456'})
    const before = JSON.stringify(peer.handler.snapshot())
    assert.equal(JSON.stringify(peer.handler.snapshot()), before)
    assert.ok(!before.includes('456'))
    p.lines.lines.set(2, {number: '789'})
    assert.notEqual(JSON.stringify(peer.handler.snapshot()), before)
})

test('pasting in Contacts invalidates the previous match and Enter never dials a name', async () => {
    const Contacts = component('phone/contacts/contacts', 'Contacts')
    const dialed = [], warnings = []
    const c = Object.assign(Object.create(Contacts.prototype), {
        state: {partners: [], users: [{exten_number: '111'}]}, isContact: true, searchQuery: 'Ann',
        _onClickMakeCall: number => dialed.push(number),
        notification: {add: message => warnings.push(message)},
        orm: {async call() { throw Error('offline') }},
    })
    const enter = value => c._onSearchContact({key: 'Enter', target: {value}})
    enter('Bob')
    const stale = c._onSearchContact({type: 'input', target: {value: 'Bob'}})
    enter('Bob')
    await c._onSearchContact({type: 'input', target: {value: '222'}})
    await stale
    enter('222')
    assert.deepEqual(dialed, ['222'])
    assert.equal(warnings.length, 2)
})

test('failed coverage lookup restores the country shown for the existing cart', async () => {
    const Catalog = component('inventory/catalog', 'NumberCatalog', {
        registry: {category: () => ({add() {}})},
    })
    const catalog = Object.assign(Object.create(Catalog.prototype), {
        state: {country: 'US', cart: [{phone: '+12025550100'}]},
        orm: {async call() { throw Error('offline') }},
    })
    const target = {value: 'GB'}
    await catalog.changeCountry({target})
    assert.equal(target.value, 'US')
    assert.equal(catalog.state.cart.length, 1)
    assert.ok(catalog.state.error)
    assert.equal(catalog.state.busy, false)
})

test('tray hangup reflects the surviving call or opens controls on a non-controlling tab', () => {
    const Tray = component('phone/tray/tray', 'PhoneSysTray')
    const p = phone()
    const tray = Object.assign(Object.create(Tray.prototype), {
        state: {inCall: true, isDisplay: false},
        bus: {trigger: () => p._onClickEndCall()},
    })
    p.bus.trigger = (_, state) => Object.assign(tray.state, state)
    p.state.remote = {mine: false}
    p.mini = {}
    tray._onClickHangUp()
    assert.deepEqual(tray.state, {inCall: true, isDisplay: true})
    p.state.remote = null
    p._disconnect = () => p.bus.trigger('busTraySetState', {inCall: true, isDisplay: true})
    p.lines.active = {}
    tray._onClickHangUp()
    assert.deepEqual(tray.state, {inCall: true, isDisplay: true})
})

test('the audio tab tray opens controls until the controller returns the line', async () => {
    const p = phone()
    let ended = 0
    p._disconnect = () => ended++
    p.toggleDisplay = () => { p.state.isDisplay = true }
    p.lines.active = {}
    p.state.controlledBy = 'second'
    await p._busPhoneHangUp()
    assert.equal(p.state.isDisplay, true)
    assert.equal(ended, 0)
    p.state.controlledBy = ''
    await p._busPhoneHangUp()
    assert.equal(ended, 1)
})

test('switching from favorites shows just the chosen call panel', () => {
    const p = phone()
    p.tabs = {phone: 'phone', favorites: 'favorites'}
    p.phoneInput = {}
    p.setLastActiveTab = () => {}
    for (const panel of ['DialingPanel', 'Keypad', 'Forward']) {
        p._onClickFavorites()
        assert.equal(p.state.isFavorites, true)
        p['_onClick' + panel]()
        assert.equal(p.state.isFavorites, false)
        assert.equal(p.state['is' + panel], true)
    }
})

test('reopening a call hides favorites, then hangup clears the international hint', async () => {
    const p = phone()
    p.mini = {}
    p.tabs = {phone: 'phone', favorites: 'favorites'}
    Object.assign(p.state, {country: 'GB', phoneNumber: '02079460001', normalized: '+442079460001', isActive: true})
    p.phoneInput = {el: {value: p.state.phoneNumber}}
    p.startCall()
    p._onClickFavorites()
    p._onClickClose()
    p.toggleDisplay()
    assert.equal(p.state.isDisplay, true)
    assert.equal(p.state.isDialingPanel, true)
    assert.equal(p.state.isFavorites, false)
    await p.endCall()
    assert.equal(p.phoneInput.el.value, '')
    assert.equal(p.state.normalized, '')
    assert.equal(p.state.country, 'GB')
})

test('the shared Call link is only added when the other form extension is absent', () => {
    const field = component('../widgets/phone_field/phone_field', 'formPhoneField.component.prototype', {
        session, formPhoneField: {component: class {}}, patch(target, props) {
            Object.defineProperties(target, Object.getOwnPropertyDescriptors(props))
        },
    })
    const widget = Object.create(field)
    assert.equal(widget.telnyxCallLink, true)
    widget.twilioShortcuts = {}
    assert.equal(widget.telnyxCallLink, false)
    assert.equal(widget.telnyxShortcuts.whatsapp, true)
})

test('the form link leaves an Asterisk web phone call to its provider', async () => {
    class PhoneField {}
    const calls = []
    const field = component('../widgets/phone_field/phone_field', 'formPhoneField.component.prototype', {
        session, status: () => 'mounted', formPhoneField: {component: class extends PhoneField {}}, patch: Object.assign,
    })
    // The Asterisk patch of the base field can load last.
    PhoneField.prototype._onClickCallButton = () => calls.push('asterisk')
    const widget = Object.create(field)
    widget._callTelnyxField = async () => calls.push('server')
    for (const services of [{connect_asterisk_phone: {}}, {connect_asterisk_phone: null}, {}]) {
        widget.env = {services}
        await widget._onClickCallButton({preventDefault() {}})
    }
    assert.deepEqual(calls, ['asterisk', 'server', 'server'])
})

test('the assistant call wizard has only the assistant-specific call action', () => {
    const arch = readFileSync(new URL('../wizard/ai_call_wizard_views.xml', import.meta.url), 'utf8')
    const target = arch.match(/<field\b[^>]*name="to_number"[^>]*>/)?.[0]
    assert.ok(target)
    assert.doesNotMatch(target, /widget="phone"/)
    assert.match(arch, /<button\b[^>]*name="action_call"[^>]*type="object"/)
})

test('without a Connect account the form keeps tel links and never saves for WhatsApp', async () => {
    const field = component('../widgets/phone_field/phone_field', 'formPhoneField.component.prototype', {
        session: {}, formPhoneField: {component: class {}}, patch: Object.assign, status: () => 'mounted',
    })
    const widget = Object.create(field)
    await widget._onClickCallButton({preventDefault() { assert.fail('blocked tel link') }})
    await widget._onClickTelnyxWhatsappMessageButton({preventDefault() {}})
    assert.equal(widget.telnyxShortcuts.whatsapp, undefined)
})

test('message composers never offer a second WhatsApp composer', () => {
    const field = component('../widgets/phone_field/phone_field', 'formPhoneField.component.prototype', {
        session, formPhoneField: {component: class {}}, status: () => 'mounted',
        patch: (target, source) => Object.defineProperties(target, Object.getOwnPropertyDescriptors(source)),
    })
    const shown = resModel => Object.assign(Object.create(field), {props: {record: {resModel}}}).telnyxShortcuts.whatsapp
    assert.equal(shown('connect.telnyx.whatsapp_composer'), false)
    assert.equal(shown('connect.telnyx.rcs_composer'), false)
    assert.equal(shown('res.partner'), session.connect_telnyx_shortcuts.whatsapp)
})

test('WhatsApp stays closed on an invalid form and opens after a successful save', async () => {
    const field = component('../widgets/phone_field/phone_field', 'formPhoneField.component.prototype', {
        session, formPhoneField: {component: class {}}, patch: Object.assign, status: () => 'mounted',
    })
    let valid = false
    const actions = []
    const widget = Object.assign(Object.create(field), {
        props: {name: 'phone', record: {data: {phone: '123'}, save: async () => valid}},
        action: {doAction: action => actions.push(action)},
    })
    const click = () => widget._onClickTelnyxWhatsappMessageButton({preventDefault() {}})
    await click()
    assert.equal(actions.length, 0)
    valid = true
    await click()
    assert.equal(actions[0].context.default_phone, '123')
})

test('restoring the page starts a fresh registration independent of the old token request', async () => {
    const p = phone()
    const requests = [], starts = []
    p.orm = {call: (_, method) => method === 'telnyx_phone_context' ?
        {scope: 'alice'} : new Promise(resolve => requests.push(resolve))}
    p.initUserAgent = () => starts.push(p.token)
    p.mini = {close() {}}
    p.peers.close = function () { this.owner = false }
    const previous = p.updateToken(true)
    await Promise.resolve()
    p._leavePhone()
    p.peers = {owner: true}
    const current = p.updateToken(true)
    await Promise.resolve()
    requests[0]({token: 'old', scope: 'alice'})
    await previous
    assert.deepEqual(starts, [])
    assert.equal(p.state.health.retrying, true)
    requests[1]({token: 'new', scope: 'alice'})
    await current
    assert.deepEqual(starts, ['new'])
    assert.equal(p.state.health.retrying, false)
})

test('a late number card never hides an incoming or replacement line', async () => {
    const p = phone()
    const cards = []
    p.dialog = {add: (_, props, options) => cards.push(options)}
    p.orm = {call: async () => ({})}
    for (const before of [null, {number: '123'}]) {
        p.lines.active = before
        const loading = p._showNumberCard('123')
        p.lines.active = {number: '456'}
        p.state.inIncoming = p.state.isDisplay = true
        await loading
        assert.equal(p.state.isDisplay, true)
        assert.equal(cards.length, 0)
    }
    p.state.inIncoming = false
    await p._showNumberCard('456')
    assert.equal(p.state.isDisplay, false)
    p.lines.active = {number: '789'}
    cards[0].onClose()
    assert.equal(p.state.isDisplay, false)
})

test('cancelling an outgoing practice call before answer is not a call failure', () => {
    const p = phone()
    const warnings = []
    p.practice = true
    p.notification = {add: message => warnings.push(message)}
    p._finishLine = () => {}
    const call = {id: 'practice-1', state: 'hangup'}
    p.lines.lines.set(call.id, {call, incoming: false, accepted: false})
    p._onTelnyxNotification({type: 'callUpdate', call})
    assert.deepEqual(warnings, [])
})

test('only the carrier can report an outgoing call as busy', async () => {
    global.document = {getElementById: id => ({id})}
    const dial = () => {
        const p = phone()
        const warnings = []
        Object.assign(p, {tabs: {}, phoneInput: {el: {}}, endCall() {}, updateToken: async () => {},
            notification: {add: message => warnings.push(message)}, notifyError() {}})
        // The SDK publishes this state synchronously, with its default cause.
        const call = {id: 'out', options: {}, direction: 'outbound', state: 'trying', muteAudio() {}, unmuteAudio() {},
            hangup(params = {}) {
                Object.assign(this, {state: 'hangup', cause: 'USER_BUSY', ...params})
                p._onTelnyxNotification({type: 'callUpdate', call: this})
            }}
        const line = p.lines.attach(call, '501')
        p._activate(line)
        return {p, call, line, warnings}
    }
    const canceled = dial()
    canceled.p._disconnect(canceled.line)
    assert.deepEqual(canceled.warnings, [])
    assert.equal(canceled.p.session, null)

    const microphone = dial()
    microphone.p._onTelnyxError({callId: 'out', error: {name: 'NotAllowedError'}, recoverable: false})
    microphone.call.hangup()
    assert.deepEqual(microphone.warnings, [])

    const lost = dial()
    lost.p.sipRegistered = false
    lost.call.hangup()
    assert.deepEqual(lost.warnings, ['The call could not be connected.'])

    for (const params of [{}, {sipCode: 486}]) {
        const busy = dial()
        busy.call.hangup(params)
        assert.deepEqual(busy.warnings, ['The number you dialed is busy.'])
    }
})

test('a new client forgets the previous page and recovers from a silent server disconnect', () => {
    const listeners = {}
    const client = {reconnect: true, on: (name, cb) => { listeners[name] = cb }, hasAutoReconnect: () => client.reconnect,
        clearReconnectToken() { this.cleared = !this.connected }, enableMicrophone() {},
        async connect() { this.connected = true }}
    const p = phone()
    const sandbox = Phone.prototype.initUserAgent.constructor('return globalThis')()
    sandbox.TelnyxWebRTC = {TelnyxRTC: function () { return client }}
    Object.assign(sandbox.window, {RTCPeerConnection: class {}, isSecureContext: true, TelnyxWebRTC: sandbox.TelnyxWebRTC})
    let recoveries = 0
    Object.assign(p, {token: 'jwt', setIncomingVolume() {}, _scheduleRecovery() { recoveries++ }})
    p.state.isActive = true
    p.initUserAgent()
    clearTimeout(p.registrationTimer)
    assert.equal(client.cleared, true)
    p.sipRegistered = true
    listeners['telnyx.socket.close']()
    assert.equal(p.sipRegistered, true)
    client.reconnect = false
    listeners['telnyx.socket.close']()
    assert.equal(p.sipRegistered, false)
    assert.equal(p.state.health.status, 'reconnecting')
    assert.equal(recoveries, 1)
    p.userAgent = null
    listeners['telnyx.socket.close']()
    assert.equal(recoveries, 1)
})

test('the bundled SDK starts a fresh session and reports a server disconnect to the phone', async t => {
    const saved = new Map(Object.entries({
        'telnyx-voice-sdk-id': 'previous-page', 'telnyx-voice-sdk-session-id': 'old',
        'telnyx-voice-sdk-session-id-stored-at': String(Date.now()),
    }))
    const sockets = []
    // A local transport. No request leaves this process.
    class WebSocket {
        constructor(url) { Object.assign(this, {url, readyState: 0, sent: []}); sockets.push(this) }
        send(text) { this.sent.push(JSON.parse(text)) }
        close() {
            this.readyState = 2
            setImmediate(() => { this.readyState = 3; this.onclose({code: 1000}) })
        }
    }
    const sandbox = {
        performance, crypto, URL, WebSocket, atob, setTimeout, clearTimeout, setInterval, clearInterval,
        sessionStorage: {getItem: key => saved.get(key) ?? null, setItem: (key, value) => saved.set(key, value),
            removeItem: key => saved.delete(key)},
        addEventListener() {}, removeEventListener() {}, navigator: {userAgent: 'test'}, HTMLMediaElement: class {}, DOMException,
        document: {getElementById: () => null, addEventListener() {}, removeEventListener() {}},
        console: {info() {}, debug() {}, log() {}, warn() {}, error() {}},
    }
    sandbox.window = sandbox
    runInNewContext(readFileSync(new URL('../static/src/lib/telnyx-webrtc.js', import.meta.url), 'utf8'), sandbox)
    const p = phone()
    const page = Phone.prototype.initUserAgent.constructor('return globalThis')()
    page.TelnyxWebRTC = sandbox.TelnyxWebRTC
    Object.assign(page.window, {RTCPeerConnection: class {}, isSecureContext: true, TelnyxWebRTC: page.TelnyxWebRTC})
    let recoveries = 0
    Object.assign(p, {token: 'jwt', setIncomingVolume() {}, _scheduleRecovery() { recoveries++ }})
    p.state.isActive = true
    p.initUserAgent()
    t.after(() => { clearTimeout(p.registrationTimer); return p.userAgent.disconnect() })
    const [socket] = sockets
    assert.ok(!socket.url.includes('previous-page'))
    socket.readyState = 1
    socket.onopen({})
    await new Promise(setImmediate)
    assert.equal(socket.sent[0].method, 'login')
    assert.equal(socket.sent[0].params.sessid, undefined)
    socket.onmessage({data: JSON.stringify({jsonrpc: '2.0', id: socket.sent[0].id, result: {sessid: 'new'}})})
    await new Promise(setImmediate)
    p.sipRegistered = true
    socket.onmessage({data: JSON.stringify({jsonrpc: '2.0', id: 'punt', method: 'telnyx_rtc.punt', params: {}})})
    await new Promise(resolve => setTimeout(resolve, 20))
    assert.equal(p.sipRegistered, false)
    assert.equal(recoveries, 1)
    assert.equal(sockets.length, 1)
})

test('an unplugged microphone moves the answered call to the remaining device', async () => {
    global.document = {getElementById: id => ({id})}
    const errors = []
    const stopped = []
    const p = Object.assign(phone(), {notifyError: message => errors.push(message)})
    const media = {getUserMedia: async () => {
        const track = {getSettings: () => ({deviceId: 'built-in'}), stop: () => stopped.push(1)}
        return {getAudioTracks: () => [track], getTracks: () => [track]}
    }}
    Object.defineProperty(navigator, 'mediaDevices', {configurable: true, value: media})
    let readyState = 'ended'
    const call = {id: 'c', options: {}, localStream: {getAudioTracks: () => [{readyState}]},
        async setAudioInDevice(id) { if (id === 'built-in') readyState = 'live' }}
    const line = p.lines.attach(call)
    line.accepted = true
    const lost = {callId: 'c', error: {code: 42002, name: 'MEDIA_DEVICE_NOT_FOUND', message: 'No microphone'}}
    p._onTelnyxError(lost)
    await new Promise(setImmediate)
    assert.equal(readyState, 'live')
    assert.equal(stopped.length, 1)
    assert.deepEqual(errors, [])
    readyState = 'ended'
    media.getUserMedia = async () => { throw new Error('none') }
    p._onTelnyxError(lost)
    await new Promise(setImmediate)
    assert.equal(errors.length, 1)
    // The SDK reports the failed replacement with its own code. One message is enough.
    media.getUserMedia = async () => {
        const track = {getSettings: () => ({deviceId: 'busy'}), stop() {}}
        return {getAudioTracks: () => [track], getTracks: () => [track]}
    }
    call.setAudioInDevice = async () => {
        p._onTelnyxError({callId: 'c', error: {code: 42003, name: 'MEDIA_GET_USER_MEDIA_FAILED', message: 'In use'}})
    }
    p._onTelnyxError(lost)
    await new Promise(setImmediate)
    assert.deepEqual(errors.slice(1), [errors[0]])
})

test('closing number details while the same line rings restores the answer buttons', async () => {
    const p = phone()
    p.lines.active = {number: '456'}
    p.state.inIncoming = p.state.isDisplay = true
    let close
    p.dialog = {add: (_, props, options) => { close = options.onClose }}
    p.orm = {call: async () => ({})}
    await p._showNumberCard('456')
    close()
    assert.equal(p.state.isDisplay, true)
})

test('Forward Enter never substitutes a partial directory match for an extension', async () => {
    const Contacts = component('phone/contacts/contacts', 'Contacts')
    const forwarded = []
    const c = Object.assign(Object.create(Contacts.prototype), {
        state: {}, isForward: true,
        orm: {call: async (_, method) => method === 'telnyx_transfer_directory' ? [] :
            [{name: 'Alice', phone_sanitized: '+12025550123'}]},
        bus: {trigger: (event, number) => forwarded.push([event, number])},
    })
    for (const value of ['501', '123456789012345678', 'Alice']) {
        await c._onSearchContact({type: 'input', target: {value}})
        c._onSearchContact({key: 'Enter', target: {value}})
    }
    assert.deepEqual(forwarded, [
        ['busPhoneMakeForward', '501'], ['busPhoneMakeForward', '123456789012345678'],
        ['busPhoneMakeForward', '+12025550123'],
    ])
})

test('mobile device picker keeps exact and pattern extensions off the cellular network', async () => {
    const script = readFileSync(new URL('../static/src/widgets/device/call_method.js', import.meta.url), 'utf8')
    const choose = runInNewContext(script.replace(/^import .*$/gm, '').replaceAll('export ', '') + '\nchooseCallingDevice', {
        Component: class {}, Dialog: {}, xml: () => '', window: {matchMedia: () => ({matches: true})},
    })
    const seen = []
    const dialog = {add(_, props, {onClose}) { seen.push(props.native); onClose() }}
    const orm = {async call(model, method, [number]) {
        assert.equal(model, 'connect.user')
        assert.equal(method, 'telnyx_mobile_dial_allowed')
        return number !== '2025550144' && !/^120255501[0-9]{2}$/.test(number)
    }}
    for (const number of ['2025550144', '12025550144', '+12025550144', '2025550123']) {
        await choose(dialog, number, [], orm)
    }
    assert.deepEqual(seen, ['', '', 'tel:+12025550144', 'tel:2025550123'])
})

test('Customer pins the original accepted line before a switch during lookup', async () => {
    global.document = {getElementById: id => ({id})}
    const p = phone()
    const attach = id => p.lines.attach({id, options: {}, direction: 'inbound', muteAudio() {},
        telnyxIDs: {telnyxCallControlId: id}}, '+1202555014' + id)
    const first = attach('1')
    const second = attach('2')
    first.accepted = true
    p.lines.select(first)
    p.state.callerId = first.callerId
    p.orm = {async call(model, method, [identity]) {
        assert.equal(method, 'telnyx_contact_call')
        assert.equal(identity.channel_sid, '1')
        return 123
    }}
    let form
    p.action = {doAction: action => { form = action }}
    const opening = p._createPartner()
    first.held = true
    assert.ok(p.lines.select(second))
    p.state.callerId = second.callerId
    await opening
    assert.equal(form.context.connect_call_id, 123)
    assert.equal(form.context.default_phone, '+12025550141')
})

test('returning to Contacts after Forward invalidates pending transfer results and restores calling', async () => {
    const Contacts = component('phone/contacts/contacts', 'Contacts', {setFocus() {}})
    const p = phone()
    const c = Object.assign(Object.create(Contacts.prototype), {
        state: {}, contactInput: {}, orm: {call: async (_, method) =>
            method === 'telnyx_transfer_directory' ? [{user_id: 7, exten_number: '501'}] : []},
    })
    p.tabs = {contacts: 'contacts', phone: 'phone', calls: 'calls'}
    p.phoneInput = {el: {}}
    p.bus.trigger = (event, detail) => {
        if (event === 'busContactSetState') c._busContactSetState(detail)
    }
    p._onClickContacts()
    c.searchQuery = 'Alice'
    p.startCall()
    await p.endCall()
    assert.equal(c.searchQuery, 'Alice')
    p.startCall()
    p._onClickForward()
    p._onClickContacts()
    assert.equal(p.state.isForward, false)
    assert.equal(c.isForward, false)
    p._onClickForward()
    assert.equal(p.state.isForward, true)
    assert.equal(c.isForward, true)
    const loading = c._contactSearchQuery({searchQuery: 'Ali'})
    await p.endCall()
    await loading
    assert.equal(p.state.isContacts, true)
    assert.equal(c.isForward, false)
    assert.equal(c.isContact, true)
    assert.equal(c.state.users.length, 0)
})

test('Contacts Enter dials the typed extension even when only an external substring matches', async () => {
    const Contacts = component('phone/contacts/contacts', 'Contacts')
    const dialed = []
    const c = Object.assign(Object.create(Contacts.prototype), {
        state: {}, isContact: true, contactSearch: 'all',
        orm: {call: async () => ({users: [], partners: [{phone_sanitized: '+12025550123'}]})},
        bus: {trigger() {}}, _onClickMakeCall: number => dialed.push(number),
    })
    for (const value of ['501', '1234567890123456', 'Alice']) {
        await c._onSearchContact({type: 'input', target: {value}})
        c._onSearchContact({key: 'Enter', target: {value}})
    }
    assert.deepEqual(dialed, ['501', '1234567890123456', '+12025550123'])
})

test('a Telnyx SIP choice cannot originate a callback through another provider', async () => {
    const p = phone()
    const calls = [], errors = []
    const device = {id: 'sip', name: 'Desk'}
    let telnyx = false
    p.dialog = {pick: () => device}
    p.orm = {async call(_, method, args, kwargs) {
        if (method === 'telnyx_call_methods') return args?.[0] && !telnyx ? [] : [device]
        if (method === 'telnyx_originate_selected' && !telnyx) throw Error('provider changed')
        calls.push([method, args[0], kwargs.telnyx_method])
    }}
    p.notifyError = message => errors.push(message)
    p.notification = {add() {}}
    await p.prepareCall({phone: '501', choose: true})
    assert.deepEqual(calls, [])
    assert.equal(errors.length, 1)
    telnyx = true
    await p.prepareCall({phone: '501', choose: true})
    assert.deepEqual(calls, [['telnyx_originate_selected', '501', 'sip']])
})

test('reconnect after another tab switches employees retires the idle SDK and rejects the new identity', async () => {
    const p = phone()
    let disconnected = 0, starts = 0
    p.userAgent = {disconnect() { disconnected++ }}
    p.initUserAgent = () => starts++
    const requests = []
    p.orm = {call: async (_, method) => {
        requests.push(method)
        return method === 'telnyx_phone_context' ? {scope: 'bob'} : {token: 'bob-token'}
    }}
    await p.updateToken(true)
    assert.equal(starts, 0)
    assert.deepEqual(requests, ['telnyx_phone_context'])
    assert.equal(disconnected, 1)
    assert.equal(p.sipRegistered, false)
    assert.equal(p.userAgent, null)
    assert.equal(p.token, null)
    assert.equal(p.state.health.status, 'error')
})

test('token refusal or an employee switch during refresh retires the idle registration', async () => {
    for (const reply of [{token: false}, {token: 'bob-token', scope: 'bob'}, {token: 'unscoped'}]) {
        const p = phone()
        let starts = 0, stops = 0
        p.userAgent = {disconnect() { stops++ }}
        p.initUserAgent = () => starts++
        p.orm = {call: async (_, method) => method === 'telnyx_phone_context' ? {scope: 'alice'} : reply}
        await p.updateToken(true)
        assert.equal(starts, 0)
        assert.equal(stops, 1)
        assert.equal(p.token, null)
        assert.equal(p.sipRegistered, false)
        assert.equal(p.state.health.status, 'error')
        if (reply.token) assert.match(p.state.health.detail, /Reload/)
    }
})

test('leaving Forward via call, history or hide restores a single click to open', () => {
    const p = phone()
    Object.assign(p, {tabs: {}, phoneInput: {}, mini: {}, setLastActiveTab() {}, getCalls() {}})
    Object.assign(p.state, {isActive: true, inCall: true, isDisplay: true})
    p._onClickForward()
    for (const method of ['_onClickPhone', '_onClickHistory', 'toggleDisplay']) {
        p[method]()
        if (!p.state.isDisplay) p.toggleDisplay()
        assert.equal(p.state.isForward, false)
        p._onClickForward()
        assert.equal(p.state.isForward, true)
        assert.equal(p.state.isContacts, true)
    }
})

test('a delayed first contact cannot open over the last selected number card', async () => {
    const p = phone()
    p.state.isDisplay = true
    const cards = []
    p.dialog = {add: (_, props) => cards.push(props.card.number)}
    let resolve
    p.orm = {call: (_, method, [number]) => number === '101' ?
        new Promise(done => { resolve = done }) : Promise.resolve({number})}
    const first = p._showNumberCard('101', 1)
    await p._showNumberCard('102', 2)
    resolve({number: '101'})
    await first
    assert.deepEqual(cards, ['102'])
})

test('SMS from a number card retains the displayed number after editing the contact', () => {
    const Card = component('phone/contacts/number_card', 'NumberCard', {Dialog: {}})
    const card = Object.assign(Object.create(Card.prototype), {
        state: {card: {partner: {id: 42}, number: '+12025550144'}},
        open: (model, id, context) => context,
    })
    const context = card.compose(true)
    assert.equal(context.default_res_id, 42)
    assert.equal(context.default_recipient_single_number_itf, '+12025550144')
    assert.equal(card.compose(false).default_recipient_single_number_itf, undefined)
})

test('remote switch cannot resume the original caller while the conference is joining', async () => {
    const start = component('phone/phone/tab_controls', 'startPhoneTabs', {
        URL, location: {href: 'https://example.test'}, crypto: {randomUUID: () => 'key'},
        PhoneTabs: class {
            constructor(scope, handler) { this.handler = handler }
            start() {}
        },
    })
    const p = phone()
    p.lines.active = {accepted: true, room: {stage: 'waiting'}}
    p.lines.lines.set(2, {accepted: true, held: true})
    p.state.controlledBy = 'peer'
    let switches = 0
    p._switchLine = () => switches++
    const {handler} = start(p)
    await handler.control('switch', null, 'peer')
    assert.equal(switches, 0)
    assert.equal(handler.snapshot().line.joining, true)
    p.session.room.stage = 'failed'
    assert.equal(handler.snapshot().line.joining, false)
    await handler.control('switch', null, 'peer')
    assert.equal(switches, 1)
})

test('editing the second number during a delayed consultation restores the original line without dialing', async () => {
    const p = phone()
    Object.assign(p.state, {inCall: true, showSecondDial: true, secondNumber: '101'})
    p.lines.active = {accepted: true, incoming: true, sid: 'first', mute() {},
        call: {hold: async () => true, unhold: async () => true}}
    const dialed = []
    p.makeCall = ({phone}) => dialed.push(phone)
    p.orm = {async call() {
        p.state.secondNumber = '102'
        return '*97*123456789012345'
    }}
    await p._dialSecond()
    assert.deepEqual(dialed, [])
    assert.equal(p.state.switchPending, false)
    assert.equal(p.state.isHeld, false)
})

test('SDK attach restores controls and audio on the recovered leg and ignores retired callbacks', async () => {
    const p = phone()
    global.document = {getElementById: id => ({id})}
    const session = {calls: {}}
    const actions = []
    const original = {id: 'a', options: {}, session, direction: 'outbound', state: 'recovering',
        muteAudio() { actions.push('old') }, unmuteAudio() { actions.push('old') }}
    const line = p.lines.attach(original, '123')
    Object.assign(line, {accepted: true, started: 42, micMuted: true})
    p._activate(line)
    const update = call => p._onTelnyxNotification({type: 'callUpdate', call})
    update(original)
    const recovered = session.calls.a = {
        id: 'a', recoveredCallId: 'a', session, state: 'recovering', options: {attach: true},
        muteAudio() { actions.push('mute') }, unmuteAudio() { actions.push('unmute') },
        dtmf(key) { actions.push(key) }, hangup() { actions.push('end') },
    }
    update(recovered)
    Object.assign(recovered, {state: 'active', direction: 'inbound', remoteStream: {id: 'new'}})
    update(recovered)
    assert.deepEqual(actions, ['mute'])
    assert.equal(line.audio.srcObject, recovered.remoteStream)
    assert.equal(line.incoming, false)
    assert.equal(line.started, 42)
    original.state = 'destroy'
    update(original)
    assert.equal(p.session, line)
    p._onClickMicrophoneMute()
    p.sendDTMF('5')
    p.endCall = () => {}
    p._disconnect(line)
    assert.deepEqual(actions, ['mute', 'unmute', '5', 'end'])
})

test('a hold reply from a retired peer cannot open a second call after recovery', async () => {
    const p = phone()
    global.document = {getElementById: id => ({id})}
    const line = p.lines.attach({id: 1, options: {}, muteAudio() {}})
    line.accepted = true
    p._activate(line)
    let reply
    line.call.hold = () => new Promise(resolve => { reply = resolve })
    const pending = withHeldLine(p, () => assert.fail('dialled without holding the replacement peer'))
    line.call = {id: 1, state: 'active', muteAudio() {}, unmuteAudio() {}, unhold() { return true }}
    reply(true)
    await pending
    assert.equal(p.state.holdPending, false)
})

test('a stale decline cannot reject the replacement caller before Owl repaints', () => {
    const p = phone()
    const dismissed = []
    p.lines.active = {number: '100'}
    p.lines.lines.set(2, {number: '200'})
    const click = guard => {
        const event = new Event('click', {cancelable: true})
        guard(event)
        if (!event.cancelBubble) dismissed.push(p.lines.other.number)
    }
    const before = p.guardLineAction
    p.lines.lines.set(2, {number: '300'})
    click(before)
    assert.deepEqual(dismissed, [])
    click(p.guardLineAction)
    assert.deepEqual(dismissed, ['300'])
})

test('Allow only approves the supervision request and mode shown on the same line', async () => {
    const p = phone()
    const approvals = []
    const line = p.lines.active = {sid: 'v3:agent', incoming: true, accepted: true, headers: new Map()}
    p.orm = {async call(_, method, args) {
        if (method === 'answer_supervision') approvals.push([...args])
        return false
    }}
    const show = (id, mode) => {
        line.assistance = p.state.assistance = {id, mode, state: 'asking'}
    }
    const allow = async guard => {
        const event = new Event('click', {cancelable: true})
        guard(event)
        if (!event.cancelBubble) await p._respondToSupervisor('allow')
    }
    show(1, 'monitor')
    const initial = p.guardLineAction
    show(2, 'monitor')
    await allow(initial)
    const listen = p.guardLineAction
    show(2, 'barge')
    await allow(listen)
    assert.deepEqual(approvals, [])
    await allow(p.guardLineAction)
    assert.deepEqual(approvals, [[2, 'v3:agent', 'barge', true]])
})

test('remote controls ignore a replacement line but survive identical heartbeats', () => {
    const p = phone()
    p.state.remote = {id: 'first', otherId: 'second'}
    const guard = p.guardLineAction
    const blocked = () => {
        const event = new Event('click', {cancelable: true})
        guard(event)
        return event.defaultPrevented
    }
    p.state.remote = {...p.state.remote}
    assert.equal(blocked(), false)
    p.state.remote = {id: 'first', otherId: 'third'}
    assert.equal(blocked(), true)
    p.state.remote = {id: 'second'}
    assert.equal(blocked(), true)
})

test('agenda calls and edits never follow selection to another activity during a refresh', async () => {
    const Agenda = component('agenda/agenda', 'CallAgenda', {
        Dialog: class {}, registry: {category: () => ({add() {}})},
    })
    const requests = []
    const shown = {id: 1, revision: 'original'}
    const selected = {id: 2, revision: 'next'}
    const agenda = Object.assign(Object.create(Agenda.prototype), {
        state: {rows: [selected], selected: 2, drafts: {2: {}}, method: 'client'},
        orm: {async call(_, method, args) { requests.push([method, ...args]) }},
        notify: {add() {}}, watchCall() {}, async load() {},
    })
    for (const command of ['call', 'reschedule', 'finish']) {
        await agenda.change(command, shown)
    }
    await agenda.change('call', {...selected, revision: 'before-number-change'})
    assert.deepEqual(requests, [])
    await agenda.change('call', selected)
    assert.deepEqual(requests, [['telnyx_agenda_call', 2, 'next', 'client']])
})

test('logging a manual call fills an empty agenda result but preserves notes typed before the refresh', async () => {
    const Agenda = component('agenda/agenda', 'CallAgenda', {
        Dialog: class {}, registry: {category: () => ({add() {}})},
    })
    for (const result of ['', 'Customer requested a written quote']) {
        let saved
        const row = {id: 5, number: '+12025550144'}
        const agenda = Object.assign(Object.create(Agenda.prototype), {
            state: {rows: [row], selected: row.id, drafts: {5: {result}}},
            dialog: {add(_, props) { saved = props.saved }},
            notify: {add() {}},
            async load() { this.state.rows = [{...row, call: {id: 77, summary: 'Discussed pricing'}}] },
        })
        agenda.manual(row)
        await saved(77)
        assert.equal(agenda.draft.result, result || 'Discussed pricing')
        agenda.useSummary()
        assert.equal(agenda.draft.result, 'Discussed pricing')
    }
})

function formWidget(twilioLast = false, mobile = true) {
    class PhoneField {}
    const formPhoneField = {component: class extends PhoneField {}}
    const globals = {
        PhoneField, formPhoneField, session, patch: Object.assign, status: widget => widget.lifecycle,
        mobileDialer: () => mobile, chooseCallingDevice: dialog => dialog.pick(),
    }
    const twilio = () => component('../../../../connect_twilio/static/src/widgets/phone_field/phone_field',
        'PhoneField.prototype', globals)
    if (!twilioLast) twilio()
    component('../widgets/phone_field/phone_field', 'PhoneField.prototype', globals)
    if (twilioLast) twilio()
    const requests = []
    const record = {
        resModel: 'res.partner', resId: 42, data: {phone: '501'},
        model: {}, askChanges: async () => {}, save: async () => true,
    }
    const orm = {async call(_, method, args, kwargs) {
        if (method === 'telnyx_call_methods') return [{id: 'client'}]
        requests.push([method, ...args, kwargs.telnyx_method])
    }}
    return Object.assign(new formPhoneField.component(), {
        requests, props: {record, name: 'phone'}, lifecycle: 'mounted', env: {services: {orm}},
        telnyxDialog: {pick: () => ({id: 'client'})},
    })
}

for (const twilioLast of [true, false]) {
    test('mobile call uses the nested contact and chosen device, Twilio last = ' + twilioLast, async () => {
        const widget = formWidget(twilioLast)
        await widget._onClickCallButton({preventDefault() {}})
        assert.deepEqual(widget.requests, [['telnyx_originate_selected', '501', 'res.partner', 42, 'client']])
    })
}

test('a rejected mobile SIP selection never falls back to the shared provider dispatcher', async () => {
    const widget = formWidget()
    const device = {id: 'sip', name: 'Desk'}
    const changed = Error('provider changed')
    let telnyx = true
    widget.telnyxDialog.pick = () => {
        telnyx = false
        return device
    }
    widget.env.services.orm.call = async (model, method, args, kwargs) => {
        if (method === 'telnyx_call_methods') return telnyx ? [device] : []
        widget.requests.push([model, method, ...args, kwargs.telnyx_method])
        if (method === 'telnyx_originate_selected' && !telnyx) throw changed
    }
    await widget._onClickCallButton({preventDefault() {}}).catch(error => assert.equal(error, changed))
    assert.deepEqual(widget.requests, [['connect.settings', 'telnyx_originate_selected', '501', 'res.partner', 42, 'sip']])
})

test('closing or replacing the source form cancels a pending call and WhatsApp composer', async () => {
    for (const close of [true, false]) {
        const widget = formWidget()
        widget.action = {doAction: () => widget.requests.push('compose')}
        const click = {preventDefault() {}}
        const call = widget._onClickCallButton(click)
        const compose = widget._onClickTelnyxWhatsappMessageButton(click)
        if (close) widget.lifecycle = 'destroyed'
        else widget.props.record = {...widget.props.record, resId: 43}
        await Promise.all([call, compose])
        assert.deepEqual(widget.requests, [])
    }
})

test('a late device choice cannot call a number edited since the picker opened', async () => {
    const widget = formWidget()
    widget.telnyxDialog.pick = () => {
        widget.props.record.data.phone = '502'
        return {id: 'client'}
    }
    await widget._onClickCallButton({preventDefault() {}})
    assert.deepEqual(widget.requests, [])
})

test('closing the composer only reloads its own clean contact', async () => {
    const widget = formWidget()
    let close, loads = 0
    const record = widget.props.record
    record.load = () => loads++
    widget.action = {doAction: (_, options) => { close = options.onClose }}
    await widget._onClickTelnyxWhatsappMessageButton({preventDefault() {}})
    record.isDirty = true
    close()
    record.isDirty = false
    widget.props.record = {...record, resId: 43}
    close()
    assert.equal(loads, 0)
    widget.props.record = record
    close()
    assert.equal(loads, 1)
})

test('Telnyx WhatsApp remains identifiable next to Infobip in either patch order', async () => {
    const xml = readFileSync(new URL('../static/src/widgets/phone_field/phone_field.xml', import.meta.url), 'utf8')
    const button = xml.match(/<a [^>]*t-on-click="_onClickTelnyxWhatsappMessageButton"[^>]*>[\s\S]*?<\/a>/)?.[0]
    assert.match(button, /title="Send WhatsApp Message via Telnyx"/)
    // Odoo hides small labels below md. The provider must remain visible on touch screens.
    assert.match(button, /<small class="[^"]*\bd-inline\b[^"]*">Telnyx<\/small>/)
    for (const telnyxFirst of [true, false]) {
        class PhoneField {}
        const formPhoneField = {component: class extends PhoneField {}}
        const globals = {PhoneField, formPhoneField, session, patch: Object.assign, status: () => 'mounted'}
        const paths = ['../widgets/phone_field/phone_field',
            '../../../../connect_infobip/static/src/widgets/phone_field/phone_field']
        for (const path of telnyxFirst ? paths : paths.reverse()) component(path, 'PhoneField.prototype', globals)
        const opened = []
        const widget = Object.assign(new formPhoneField.component(), {
            props: {name: 'phone', record: {resModel: 'res.partner', resId: 7, data: {phone: '501'}, save: async () => true}},
            action: {doAction: action => opened.push(action)},
        })
        const click = {preventDefault() {}}
        await widget._onClickInfobipWhatsappMessageButton(click)
        await widget._onClickTelnyxWhatsappMessageButton(click)
        assert.deepEqual(opened.map(a => a.res_model), ['connect.infobip.whatsapp_composer', 'connect.telnyx.whatsapp_composer'])
        assert.match(opened[1].name, /Telnyx/)
        assert.equal(opened[1].context.default_phone, '501')
        assert.equal(opened[1].context.active_id, 7)
    }
})

for (const mobile of [false, true]) {
    test('Call waits for the phone onchange before reading the destination, mobile = ' + mobile, async () => {
        const widget = formWidget(false, mobile)
        const record = widget.props.record
        let finish
        const update = new Promise(resolve => { finish = resolve })
        record.askChanges = () => update
        const pending = widget._onClickCallButton({preventDefault() {}})
        assert.deepEqual(widget.requests, [])
        record.data.phone = '502'
        finish()
        await pending
        const method = mobile ? 'telnyx_originate_selected' : 'originate_call'
        assert.deepEqual(widget.requests, [[method, '502', 'res.partner', 42, mobile ? 'client' : undefined]])
    })
}

test('Call accepts onchange formatting but cancels after another manual edit', async () => {
    for (const edit of [false, true]) {
        const widget = formWidget(false, false)
        const record = widget.props.record
        const input = Object.assign(new EventTarget(), {value: '02079460002'})
        const click = {preventDefault() {}, currentTarget: {closest: () => ({querySelector: () => input})}}
        const pending = widget._onClickCallButton(click)
        if (edit) {
            input.value = '02079460003'
            input.dispatchEvent(new Event('input'))
        }
        record.data.phone = input.value = edit ? '+442079460003' : '+442079460002'
        await pending
        assert.deepEqual(widget.requests, edit ? [] : [['originate_call', '+442079460002', 'res.partner', 42, undefined]])
    }
})

test('Call ignores a duplicate click until the originate request settles', async () => {
    const widget = formWidget(false, false)
    let count = 0, finish
    const response = new Promise(resolve => { finish = resolve })
    widget.env.services.orm.call = () => { count++; return response }
    const click = () => widget._onClickCallButton({preventDefault() {}})
    const first = click()
    await Promise.resolve()
    const second = click()
    finish()
    await Promise.all([first, second])
    assert.equal(count, 1)
    await click()
    assert.equal(count, 2)
})

test('voice preview ignores superseded samples and refuses invalid speeds before a request', async () => {
    const Voice = component('../widgets/voice_field/voice_field', 'TelnyxVoiceField', {
        AutoComplete: class {}, standardFieldProps: {}, registry: {category: () => ({add() {}})},
        Audio: class { constructor() { assert.fail('stale sample played') } },
    })
    const data = {voice: 'A', speed: 1, greeting: 'Welcome'}
    let warnings = 0, requests = 0
    const field = Object.assign(Object.create(Voice.prototype), {
        props: {record: {data}, name: 'voice', speedField: 'speed', textField: 'greeting'},
        state: {}, notification: {add() { warnings++ }},
        orm: {async call() { requests++; return {audio: 'ignored'} }},
    })
    for (const change of [{voice: 'B'}, {speed: 1.2}, {greeting: 'Good morning'}]) {
        const pending = field.playSample()
        Object.assign(data, change)
        await pending
        assert.equal(field.state.playing, false)
    }
    data.speed = 0
    await field.playSample()
    assert.equal(requests, 3)
    assert.equal(warnings, 1)
})

test('Contacts and second lines use the resolved extension or international destination', async () => {
    const Contacts = component('phone/contacts/contacts', 'Contacts')
    for (const [number, expected] of [
        ['8'.repeat(16), '8'.repeat(16)],
        ['8'.repeat(18), '8'.repeat(18)],
        ['12025550144', '12025550144'],
        ['12025550144', '+12025550144'],
        ['0012025550144', '0012025550144'],
        ['0012025550144', '+12025550144'],
    ]) {
        const p = phone()
        const lookups = []
        p.orm = {async call(model, method, args) {
            lookups.push([model, method, ...args])
            return expected
        }}
        const destinations = []
        p.userAgent = {newCall(options) {
            destinations.push(options.destinationNumber)
            return {id: destinations.length, options}
        }}
        p._resolveCaller = () => {}
        global.document = {getElementById: id => ({id})}
        let dialing
        const contacts = Object.assign(Object.create(Contacts.prototype), {
            isContact: true, searchQuery: number,
            bus: {trigger(event, props) {
                if (event === 'busPhoneMakeCall') dialing = p.prepareCall(props)
            }},
        })
        contacts._onSearchContact({key: 'Enter', target: {value: number}})
        await dialing
        assert.deepEqual(destinations, [expected])
        Object.assign(p.session, {accepted: true, held: true, mute() {}})
        Object.assign(p.state, {showSecondDial: true, secondNumber: number, isHeld: true})
        await p._dialSecond()
        assert.deepEqual(destinations, [expected, expected])
        const lookup = ['connect.user', 'telnyx_dial_destination', number]
        assert.deepEqual(lookups, [lookup, lookup])
    }
})

test('ambiguous extensions stop dialing while an explicit plus stays external', async () => {
    const p = phone()
    const actions = []
    p.makeCall = ({phone}) => actions.push(phone)
    p.notifyError = () => actions.push('warning')
    p.orm = {async call() { throw Error('ambiguous extension') }}
    await p.prepareCall({phone: '12025550144'})
    await p.prepareCall({phone: '+12025550144'})
    assert.deepEqual(actions, ['warning', '+12025550144'])
})

test('a failed or cleared phone edit cannot dial the previous value', async () => {
    for (const value of ['501', false]) {
        const widget = formWidget(false, false)
        const input = Object.assign(new EventTarget(), {value: '502'})
        const currentTarget = {closest: () => ({querySelector: () => input})}
        const pending = widget._onClickCallButton({preventDefault() {}, currentTarget})
        widget.props.record.data.phone = value
        await pending
        assert.deepEqual(widget.requests, [])
    }
})

test('an unverified long number cannot reach the local or remote dialer', async () => {
    for (const owner of [false, true]) {
        const p = phone()
        const actions = []
        p.peers = {owner, command: () => actions.push('remote')}
        p.state.health.status = 'ready'
        p.makeCall = () => actions.push('local')
        p.notifyError = () => actions.push('warning')
        p.orm = {async call() { throw Error('offline') }}
        await p.prepareCall({phone: '12025550144'})
        assert.deepEqual(actions, ['warning'])
        p.orm.call = async () => '12025550144'
        const pending = p.prepareCall({phone: '12025550144'})
        p.state.phoneNumber = '102'
        await pending
        assert.deepEqual(actions, ['warning'])
        await p.prepareCall({phone: '12025550144'})
        assert.deepEqual(actions, ['warning', owner ? 'local' : 'remote'])
    }
})

test('employee phone edits identify the clicked field on mobile and desktop', async () => {
    for (const mobile of [true, false]) {
        const widget = formWidget(false, mobile)
        widget.props.name = 'private_phone'
        Object.assign(widget.props.record, {resModel: 'hr.employee', data: {private_phone: '0456998877'}})
        let clicked
        widget.env.services.orm.call = async (_, method, args, kwargs) => {
            if (method === 'telnyx_call_methods') return [{id: 'client'}]
            clicked = kwargs.telnyx_phone_field
        }
        await widget._onClickCallButton({preventDefault() {}})
        assert.equal(clicked, 'private_phone')
    }
})

test('RCS reply does not offer a nested WhatsApp shortcut', async () => {
    const field = component('../widgets/phone_field/phone_field', 'formPhoneField.component.prototype', {
        session, formPhoneField: {component: class {}}, patch(target, props) {
            Object.defineProperties(target, Object.getOwnPropertyDescriptors(props))
        },
    })
    const widget = Object.create(field)
    widget.props = {record: {resModel: 'connect.telnyx.rcs_composer'}}
    assert.equal(widget.telnyxShortcuts.whatsapp, false)
    assert.equal(widget.telnyxShortcuts.call, true)
    widget.props.record.save = () => assert.fail('transient origin')
    await widget._onClickTelnyxWhatsappMessageButton({preventDefault() {}})
})

test('translated messages are formatted with sprintf because _t ignores values before Odoo 17', () => {
    for (const name of ['components/phone/phone/phone.js', 'components/flow/designer.js',
        'components/inventory/order_comments.js']) {
        const source = readFileSync(new URL('../static/src/' + name, import.meta.url), 'utf8')
        assert.doesNotMatch(source, /_t\(\s*"(?:[^"\\]|\\.)*"\s*,\s*[^)\s]/)
        assert.match(source, /sprintf\(_t\(/)
    }
})

test('typed DTMF follows the entered character instead of the released key', () => {
    const p = phone()
    const sent = []
    p.state.inCall = true
    p.sendDTMF = key => sent.push(key)
    const target = {value: '20255#'}
    p._onPhoneInput({data: '#', target})
    p._onEnterPhoneNumber({key: '3', target})
    assert.deepEqual(sent, ['#'])
    assert.equal(target.value, '')
    p._onPhoneInput({data: null, target: {value: '4111'}})
    assert.deepEqual(sent, ['#'])
})

test('a saved number with separators reaches the SDK as a valid address', async () => {
    for (const [number, expected] of [['+1 (202) 555-0144', '+12025550144'], ['12-34', '1234'], ['*98*12', '*98*12']]) {
        const p = phone()
        const dialed = []
        p.makeCall = ({phone}) => dialed.push(phone)
        await p.prepareCall({phone: number})
        assert.deepEqual(dialed, [expected])
    }
})

test('the tray offers hangup while the mini phone or a dialog hides the panel', () => {
    const p = phone()
    const events = []
    p.bus = {trigger: (name, detail) => events.push([name, detail.isDisplay, detail.inCall])}
    Object.assign(p.state, {isDisplay: false, inCall: true})
    p._syncTray()
    Object.assign(p.state, {isDisplay: true, inCall: false, remote: {}})
    p._syncTray()
    p.state.remote = null
    p._syncTray()
    assert.deepEqual(events, [
        ['busTraySetState', false, true], ['busTraySetState', true, true], ['busTraySetState', true, false],
    ])
})

test('a call during the microphone prompt replaces the instruction to speak', async () => {
    const tracks = [{stop() { this.stopped = true }}]
    const window = {AudioContext: true}
    const Checks = component('phone/phone/checks', 'PhoneChecks', {
        window, Dialog: {}, microphoneConstraints, clearInterval,
        AudioContext: class { async resume() {} async close() {} },
        navigator: {mediaDevices: {async getUserMedia() {
            checks.health.busy = true
            return {getTracks: () => tracks}
        }}},
    })
    const checks = Object.assign(Object.create(Checks.prototype), {health: {}, state: {}, props: {}})
    await checks.testMicrophone()
    assert.ok(tracks[0].stopped)
    assert.equal(checks.state.checking, false)
    assert.equal(checks.state.message, 'Microphone check stopped for a call.')
})

test('images used by the phone templates exist in this module', () => {
    const favorites = readFileSync(
        new URL('../static/src/components/phone/favorites/favorites.xml', import.meta.url), 'utf8')
    const [, path] = favorites.match(/'\/connect_telnyx\/([^']+\.jpg)'/)
    assert.ok(readFileSync(new URL('../' + path, import.meta.url)).length)
})

test('favorites show the own name of a contact, including names with a comma', async () => {
    const Favorites = component('phone/favorites/favorites', 'Favorites', {user: {userId: 1}})
    const favorites = Object.assign(Object.create(Favorites.prototype), {state: {}, orm: {
        async searchRead(model, domain, fields, options) {
            assert.equal(options?.limit, undefined)
            if (model === 'res.partner') return [{id: 1, name: 'Acme, Inc.'}, {id: 2, name: 'Bob'}, {id: 3, name: false}]
            return [
                {id: 1, partner: [1, 'Acme, Inc.']}, {id: 2, partner: [2, 'Acme, Inc., Bob']},
                {id: 3, partner: [3, 'Acme, Inc., Invoice']}, {id: 4, partner: false, name: '+12025550144'},
            ]
        },
    }})
    await favorites.getFavorites()
    assert.deepEqual(favorites.state.favorites.map(row => row.partnerName),
        ['Acme, Inc.', 'Bob', 'Acme, Inc., Invoice', undefined])
    const read = favorites.orm.searchRead
    favorites.orm.searchRead = async (model, ...args) => {
        if (model === 'res.partner') throw new Error('offline')
        return read(model, ...args)
    }
    await favorites.getFavorites()
    assert.equal(favorites.state.favorites[1].partnerName, 'Acme, Inc., Bob')
})

test('choosing a contact during a call explains how to add a second person', async () => {
    for (const remote of [false, true]) {
        const p = phone()
        const notices = []
        p.notification = {add: message => notices.push(message)}
        p.makeCall = () => assert.fail('a second call must not start')
        if (remote) p.state.remote = {id: 'other-tab'}
        else p.lines.active = {accepted: true}
        await p.prepareCall({phone: '501'})
        assert.equal(notices.length, 1)
        assert.match(notices[0], /Add/)
    }
})
