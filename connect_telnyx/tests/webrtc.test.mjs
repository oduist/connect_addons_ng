import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import test from 'node:test'
import {runInNewContext} from 'node:vm'
import {webcrypto} from 'node:crypto'
import {performance} from 'node:perf_hooks'

const bundle = readFileSync(new URL('../static/src/lib/telnyx-webrtc.js', import.meta.url), 'utf8')

function loadPhone() {
    // The test clock and transport are local. Never open a socket or request a microphone.
    const sandbox = {
        performance, crypto: webcrypto, setTimeout, clearTimeout, setInterval, clearInterval,
        navigator: {userAgent: 'test'}, document: {getElementById: () => null},
        HTMLMediaElement: class {}, console: {info() {}, debug() {}, log() {}, warn() {}, error() {}},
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
