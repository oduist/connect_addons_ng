import assert from 'node:assert/strict'
import {readdirSync, readFileSync} from 'node:fs'
import test from 'node:test'
import {runInNewContext} from 'node:vm'
import {webcrypto} from 'node:crypto'
import {performance} from 'node:perf_hooks'

const bundle = readFileSync(new URL('../static/src/lib/telnyx-webrtc.js', import.meta.url), 'utf8')

function loadPhone(mediaDevices) {
    // The test clock and transport are local. Never open a socket or request a microphone.
    const sandbox = {
        performance, crypto: webcrypto, setTimeout, clearTimeout, setInterval, clearInterval,
        navigator: {userAgent: 'test', mediaDevices}, document: {getElementById: () => null},
        HTMLMediaElement: class {}, DOMException, console: {info() {}, debug() {}, log() {}, warn() {}, error() {}},
    }
    runInNewContext(bundle, sandbox)
    return sandbox.TelnyxWebRTC
}

for (const stage of ['_onIceSdp', '_onTrickleIceSdp']) {
    test('a late ' + stage + ' offer after a private call cannot dial again', async () => {
        const {Call} = loadPhone()
        const sent = []
        const session = {
            calls: {}, options: {enableCallReports: false}, mediaConstraints: {audio: false, video: false},
            uuid: 'local', trackCallReportUpload() {},
            async execute(message) { sent.push(message); return {} },
        }
        const call = new Call(session, {id: 'invitation', audio: false, video: false})
        call.direction = 'inbound'
        await call.hangup({}, false)
        assert.equal(call.state, 'destroy')
        // Replay the pending browser callback that raced with the SIP hangup in the live test.
        call[stage]({type: 'offer', sdp: 'v=0\r\na=candidate:1 1 UDP 1 127.0.0.1 4454 typ host\r\n'})
        await new Promise(resolve => setImmediate(resolve))
        assert.equal(sent.length, 0)
        assert.equal(call.state, 'destroy')
    })
}

test('the bundled SDK publishes a replacement handle during Attach before media starts', async () => {
    const {Call} = loadPhone()
    const {PhoneLines} = await import('../static/src/components/phone/phone/lines.js')
    global.document = {getElementById: id => ({id})}
    const session = {
        calls: {}, options: {enableCallReports: false}, mediaConstraints: {audio: false, video: false},
        uuid: 'local', trackCallReportUpload() {},
    }
    const lines = new PhoneLines()
    const options = {id: 'dialog', audio: false, video: false, onNotification({call}) {
        const line = lines.lines.get(call.id)
        if (line && line.call !== call) line.bindRecovery(call)
    }}
    const old = new Call(session, options)
    old.direction = 'outbound'
    const line = lines.attach(old)
    await old.hangup({isRecovering: true}, false)
    const replacement = new Call(session, {...options, recoveredCallId: old.id, attach: true})
    assert.equal(line.call, replacement)
    assert.equal(replacement.options.remoteElement, line.audio.id)
    assert.equal(line.incoming, false)
    await replacement.hangup({}, false)
})

test('a replacement microphone that cannot be opened keeps the answered call', async () => {
    const {replaceMicrophone} = await import('../static/src/components/phone/phone/lines.js')
    const spare = {stop() {}, getSettings: () => ({deviceId: 'spare'})}
    const media = {async getUserMedia({audio}) {
        if (audio !== true) throw Object.assign(new Error('in use'), {name: 'NotReadableError'})
        return {getAudioTracks: () => [spare], getTracks: () => [spare]}
    }}
    Object.defineProperty(navigator, 'mediaDevices', {configurable: true, value: media})
    const {Call} = loadPhone(media)
    const session = {
        calls: {}, options: {enableCallReports: false}, mediaConstraints: {audio: false, video: false},
        uuid: 'local', trackCallReportUpload() {},
    }
    const call = new Call(session, {id: 'answered', audio: false, video: false})
    const track = {kind: 'audio', readyState: 'ended', getSettings: () => ({}), stop() {}}
    call.options.localStream = {getAudioTracks: () => [track], getVideoTracks: () => [], getTracks: () => [track]}
    call.peer = {instance: {getSenders: () => [{track}]}, close() {}}
    const hangups = []
    call.hangup = async options => { hangups.push(options) }
    assert.equal(await replaceMicrophone(call), false)
    assert.deepEqual(hangups, [])
    // The public method ends the call on the same failure.
    await call.setAudioInDevice('spare')
    assert.equal(hangups.length, 1)
})

test('no component asks useService for the bus, which fails before Odoo 18', () => {
    // The bus declares "async: true". useService then tries to iterate over it.
    const root = new URL('../static/src/', import.meta.url)
    const files = readdirSync(root, {recursive: true}).filter(path => path.endsWith('.js') && !path.startsWith('lib/'))
    assert.ok(files.length > 30)
    for (const path of files) {
        assert.doesNotMatch(readFileSync(new URL(path, root), 'utf8'), /useService\(["'](?:bus_service|rpc)["']\)/, path)
    }
})
