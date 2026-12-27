import test from 'node:test'
import assert from 'node:assert/strict'
import {randomUUID} from 'node:crypto'
import {readFileSync} from 'node:fs'
import {runInNewContext} from 'node:vm'
import {PhoneTabs} from '../static/src/components/phone/phone/tabs.js'

const tick = (ms = 10) => new Promise(resolve => setTimeout(resolve, ms))

function lab(t) {
    const channels = new Set()
    const locks = new Set()
    const events = []
    const nodes = []
    const browser = {
        BroadcastChannel: class {
            constructor(name) { this.name = name; channels.add(this) }
            postMessage(msg) {
                events.push(msg)
                for (const other of channels) if (other !== this && other.name === this.name) {
                    queueMicrotask(() => other.onmessage({data: structuredClone(msg)}))
                }
            }
            close() { channels.delete(this) }
        },
        crypto: {randomUUID},
        navigator: {locks: {
            async request(name, options, hold) {
                await Promise.resolve()
                if (locks.has(name)) return hold(null)
                locks.add(name)
                try { await hold({name}) } finally { locks.delete(name) }
            },
        }},
        open(url) { this.url = url },
    }
    function tab(scope = 'a', invite) {
        const handler = {
            actions: [],
            state: {status: 'ready', line: null},
            acquired() { this.registrations = (this.registrations || 0) + 1 },
            busy() { return Boolean(this.state.line) },
            snapshot() { return this.state },
            received(data) { this.view = data },
            lost() { this.view = null },
            relinquish() { this.left = true },
            control(...args) { this.actions.push(args) },
            unavailable() { this.blocked = true },
            peerClosed(id) { this.gone = id },
        }
        const item = new PhoneTabs(scope, handler, browser)
        nodes.push(item)
        item.start(invite)
        return item
    }
    t.after(() => nodes.forEach(tab => tab.close()))
    return {tab, browser, events}
}

test('simultaneous tabs elect one registration per operator, then fail over on close', async t => {
    const {tab} = lab(t)
    const a = tab(), b = tab(), c = tab('other')
    await tick()
    assert.equal(a.owner, true)
    assert.equal(b.owner, false)
    assert.equal(c.owner, true)
    assert.equal(b.handler.registrations, undefined)
    a.handler.state.line = {id: 'call-1'}
    a.publish()
    await tick()
    assert.equal(b.snapshot.line.id, 'call-1')
    assert.equal(c.snapshot, null)
    a.close()
    await tick(120)
    assert.equal(b.owner, true)
    assert.equal(b.handler.registrations, 1)
    assert.equal(b.handler.actions.length, 0)
})

test('old, duplicated and stale controls never apply to a later call', async t => {
    const {tab, events} = lab(t)
    const a = tab(), b = tab()
    await tick()
    a.handler.state.line = {id: 'call-1'}
    a.publish()
    await tick()
    assert.equal(b.command('hold'), true)
    await tick()
    const control = events.find(e => e.type === 'control')
    a.receive(control)
    a.receive({...control, at: Date.now() - 15000, message: 'expired'})
    a.receive({...control, generation: 'previous', message: 'old'})
    a.handler.state.line = {id: 'call-2'}
    a.receive({...control, message: 'late'})
    await tick()
    assert.deepEqual(a.handler.actions, [['hold', null, b.id]])
    assert.equal(b.snapshot.line.id, 'call-2')
    b.close()
    await tick()
    assert.equal(a.handler.gone, b.id)
})

test('move only an idle registration into the explicitly opened phone window', async t => {
    const {tab, browser} = lab(t)
    const a = tab()
    await tick()
    a.handler.state.line = {id: 'call-1'}
    assert.equal(a.openWindow(), false)
    a.handler.state.line = null
    assert.equal(a.openWindow(), true)
    assert.match(browser.url, /^\/web\?tnx_window=/)
    const other = tab('a', 'unknown')
    await tick()
    assert.equal(other.owner, false)
    assert.equal(a.owner, true)
    const popup = tab('a', browser.url.split('=')[1])
    await tick(155)
    assert.equal(a.handler.left, true)
    assert.equal(popup.owner, true)
    assert.equal(other.owner, false)
    assert.equal(a.ownerId, popup.id)
    assert.equal(popup.openWindow(), false)
})

test('a closing tab cannot acquire a lock requested on the previous page', async t => {
    const {tab} = lab(t)
    const a = tab()
    a.close()
    await tick()
    assert.equal(a.handler.registrations, undefined)
    const b = tab()
    await tick()
    assert.equal(b.owner, true)
})

test('single-tab fallback needs neither locks nor message channels', () => {
    let count = 0
    const a = new PhoneTabs('lab', {acquired() { count++ }}, {navigator: {}})
    a.start()
    assert.equal(count, 1)
    assert.equal(a.shared, false)
    assert.equal(a.openWindow(), false)
    a.close()
})

test('pending dial during disconnect cannot strand the audio lock', async t => {
    const {tab, browser} = lab(t)
    const a = tab()
    await tick()
    let disconnect
    a.handler.relinquish = () => new Promise(resolve => { disconnect = resolve })
    assert.ok(a.openWindow())
    const popup = tab('a', browser.url.split('=')[1])
    await tick()
    assert.ok(a.moving)
    a.handler.busy = () => true
    disconnect()
    await tick(155)
    assert.equal(a.owner, false)
    assert.equal(popup.owner, true)
    assert.equal(popup.handler.registrations, 1)
    assert.equal(a.ownerId, popup.id)
})

test('a peer restores its panel when the audio tab closes and its clock after a page restore', t => {
    const source = readFileSync(new URL('../static/src/components/phone/phone/tab_controls.js', import.meta.url), 'utf8')
    let handler
    const clocks = []
    const start = runInNewContext(source.replace(/^import .*$/gm, '').replace('export function', 'function') + '\nstartPhoneTabs', {
        URL, Date, location: {href: 'https://odoo.example/odoo'}, _t: text => text,
        setInterval: tick => clocks.push(tick), clearInterval() {},
        PhoneTabs: class { constructor(scope, h) { this.id = 'peer'; handler = h } start() {} },
    })
    const phone = {
        state: {health: {}, remote: null, isDisplay: false}, props: {token_data: {scope: 'a'}},
        bus: {trigger() {}}, phoneInput: {}, _health() {},
    }
    start(phone)
    const snapshot = {status: 'ready', line: {id: 'call', started: Date.now() - 5000}}
    handler.received(snapshot)
    handler.received(snapshot)
    assert.equal(clocks.length, 1)
    assert.equal(phone.state.isDisplay, true)
    phone.peerClock = null
    handler.received(snapshot)
    assert.equal(clocks.length, 2)
    handler.lost()
    assert.equal(phone.state.remote, null)
    assert.equal(phone.state.isDisplay, false)
})
