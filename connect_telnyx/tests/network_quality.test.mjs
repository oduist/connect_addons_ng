import test from "node:test"
import assert from "node:assert/strict"
import {NetworkMeter, estimateQuality, startQuality, showLineQuality, finishQuality, networkCheck}
    from "../static/src/components/phone/phone/network_quality.js"

function audio(received = 99, lost = 1, id = "a") {
    return {type: "inbound-rtp", kind: "audio", id, packetsLost: lost,
        packetsReceived: received, jitter: 0.012, trackIdentifier: "private"}
}

function stats(...rows) {
    return new Map(rows.map((row, i) => [row.id || i, row]))
}

test("network meter selects audio and the active pair, uses milliseconds and counts each packet once", () => {
    const meter = new NetworkMeter()
    const sample = stats(audio(), {...audio(400, 6, "v"), kind: "video"},
        {type: "transport", selectedCandidatePairId: "good"},
        {type: "candidate-pair", state: "succeeded", id: "bad", nominated: true, currentRoundTripTime: 1.1},
        {type: "candidate-pair", state: "succeeded", id: "good", currentRoundTripTime: .037, address: "private"})
    const first = meter.add(sample)
    assert.deepEqual(first, {received: 99, lost: 1, samples: 1, jitter: 12, rtt: 37})
    assert.equal(meter.add(sample), undefined)
    const second = meter.add(stats({...audio(196, 4), jitter: .014},
        {type: "remote-inbound-rtp", mediaType: "audio", roundTripTime: .047}))
    assert.deepEqual(second, {received: 196, lost: 4, samples: 2, jitter: 13, rtt: 42})
    assert.deepEqual(estimateQuality(second), {loss: "2.00", mos: "3.62", jitter: 13, rtt: 42})
    const switched = meter.add(stats(audio(100, 2, "b")))
    assert.equal(switched.received, 296)
    assert.equal(switched.lost, 6)
    assert.equal(meter.add(stats(audio(10, -1, "b"))).received, 306)
})

test("missing metrics stay unknown, genuine zero is displayed and high loss never improves MOS", () => {
    const meter = new NetworkMeter()
    assert.equal(meter.add(stats({type: "outbound-rtp", kind: "audio"})), undefined)
    assert.equal(meter.counters(), null)
    const incomplete = meter.add(stats({...audio(), jitter: undefined}))
    assert.deepEqual(estimateQuality(incomplete), {loss: "1.00", mos: null, jitter: null, rtt: null})
    const complete = meter.add(stats({...audio(100, 0), jitter: 0},
        {type: "remote-inbound-rtp", mediaType: "audio", roundTripTime: 0}))
    assert.equal(estimateQuality(complete).jitter, 0)
    assert.ok(Number(estimateQuality(complete).mos) > 4)
    assert.equal(estimateQuality({...complete, rtt: 56000, lost: 99999}).mos, "1.00")
})

function fixture() {
    const sent = []
    const line = {incoming: true, sid: "leg-a", call: {id: "uuid", peer: {instance: {getStats: async () => stats(audio())}}}}
    const phone = {session: line, orm: {call: async (...args) => sent.push(args)}, state: {health: {}},
        props: {token_data: {saveQuality: true}}}
    return {phone, line, sent}
}

test("an audio line reports only approved scalar fields and never persists twice", async t => {
    t.mock.timers.enable({apis: ['setTimeout']})
    const {phone, line, sent} = fixture()
    startQuality(phone, line)
    t.mock.timers.tick(1000)
    await Promise.resolve()
    assert.equal(phone.state.health.audio.loss, '1.00')
    line.ended = true
    await finishQuality(phone, line)
    await finishQuality(phone, line)
    assert.equal(sent.length, 1)
    assert.deepEqual(sent[0].slice(0, 3), ['connect.channel', 'telnyx_save_quality', [
        {channel_sid: 'leg-a'}, {received: 99, lost: 1, samples: 1, jitter: 12, rtt: null}]])
})

test("late stats never move to a new line or escape from practice and opt-out calls", async t => {
    t.mock.timers.enable({apis: ['setTimeout']})
    const {phone, line, sent} = fixture()
    let done
    line.call.peer.instance.getStats = () => new Promise(resolve => {done = resolve})
    startQuality(phone, line)
    t.mock.timers.tick(1000)
    phone.session = {qualityView: {mos: '4.20'}}
    showLineQuality(phone, phone.session)
    line.ended = true
    await finishQuality(phone, line)
    done(stats(audio()))
    await Promise.resolve()
    assert.equal(phone.state.health.audio.mos, '4.20')
    assert.equal(sent.length, 0)
    const other = fixture().line
    phone.practice = true
    startQuality(phone, other)
    assert.equal(other.meter, undefined)
    phone.practice = false
    phone.props.token_data.saveQuality = false
    other.meter = new NetworkMeter()
    other.meter.add(stats(audio()))
    await finishQuality(phone, other)
    assert.equal(sent.length, 0)
})

test("network check only uses the idle registered audio tab, throttles retries and handles timeout", async t => {
    t.mock.timers.enable({apis: ['setTimeout']})
    let requests = 0
    const client = {speedTest: async bytes => {
        requests++
        if (bytes === 65536) return {upKps: '1024', downKps: '2048'}
    }}
    const phone = {userAgent: client, sipRegistered: true, peers: {owner: true}}
    for (const flag of [{practice: true}, {session: {}}, {peers: {owner: false}}, {sipRegistered: false}]) {
        assert.equal(await networkCheck({...phone, ...flag}), null)
    }
    assert.equal(requests, 0)
    assert.deepEqual(await networkCheck(phone), {up: 1024, down: 2048})
    assert.equal(await networkCheck(phone), null)
    assert.equal(requests, 1)
    const pending = networkCheck({...phone, networkTestUntil: 0, userAgent: {speedTest: () => new Promise(() => {})}})
    t.mock.timers.tick(8000)
    assert.equal(await pending, null)
})
