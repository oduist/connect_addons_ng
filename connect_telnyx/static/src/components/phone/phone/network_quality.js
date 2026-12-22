/** @odoo-module **/

// Only counters cross the ORM boundary. The browser stats object also holds
// interface addresses, tracks and certificates and must never be serialized.
function seconds(value) {
    return Number.isFinite(value) && value >= 0 && value <= 60 ? value * 1000 : null
}

export function estimateQuality({received, lost, jitter, rtt}) {
    const loss = 100 * lost / (received + lost)
    let mos = null
    if (rtt !== null && jitter !== null) {
        const delay = jitter + rtt / 2
        const penalty = .024 * delay + .11 * Math.max(0, delay - 177.3)
        const r = Math.max(0, 93.2 - penalty - 20 * Math.log1p(loss))
        mos = Math.max(1, 1 + .035 * r + 7e-6 * r * (r - 60) * (100 - r)).toFixed(2)
    }
    return {loss: loss.toFixed(2), mos, jitter, rtt}
}

export class NetworkMeter {
    samples = 0
    received = 0
    lost = 0
    jitter = 0
    rtt = 0
    jitterCount = 0
    rttCount = 0
    streams = new Map()

    add(stats) {
        if (this.samples >= 100000) return
        const rows = [...stats.values()]
        let rtt = null
        let inbound = 0
        let jitter = null
        for (const row of rows) {
            if ((row.kind || row.mediaType) !== 'audio') continue
            if (row.type === 'remote-inbound-rtp') {
                rtt ??= seconds(row.roundTripTime)
                continue
            }
            if (row.type !== 'inbound-rtp' || row.isRemote ||
                !Number.isSafeInteger(row.packetsReceived) || row.packetsReceived < 1 ||
                !Number.isSafeInteger(row.packetsLost)) continue
            // Counters are cumulative. Preserve prior audio after an SSRC
            // change without summing the same packets on every tick.
            const id = row.id ?? row.ssrc
            const last = this.streams.get(id)
            const reset = !last || row.packetsReceived < last.received
            const received = row.packetsReceived - (reset ? 0 : last.received)
            const lost = Math.max(0, row.packetsLost)
            this.received += received
            this.lost += lost - (reset ? 0 : last.lost)
            this.streams.set(id, {received: row.packetsReceived, lost})
            if (received > 0) {
                inbound += received
                jitter ??= seconds(row.jitter)
            }
        }
        if (!inbound) return
        if (rtt === null) {
            const pairId = rows.find(row => row.type === 'transport' && row.selectedCandidatePairId)?.selectedCandidatePairId
            const pairs = rows.filter(row => row.type === 'candidate-pair' && row.state === 'succeeded' &&
                (pairId ? row.id === pairId : row.nominated))
            if (pairs.length === 1) rtt = seconds(pairs[0].currentRoundTripTime)
        }
        if (jitter !== null) { this.jitter += jitter; this.jitterCount++ }
        if (rtt !== null) { this.rtt += rtt; this.rttCount++ }
        this.samples++
        return this.counters()
    }

    counters() {
        if (!this.samples) return null
        return {
            received: this.received, lost: this.lost, samples: this.samples,
            jitter: this.jitterCount ? Math.round(this.jitter / this.jitterCount) : null,
            rtt: this.rttCount ? Math.round(this.rtt / this.rttCount) : null,
        }
    }
}

export function showLineQuality(phone, line) {
    phone.state.health.audio = line?.qualityView ?? null
}

export function startQuality(phone, line) {
    if (phone.practice || line.ended || line.meter) return
    const meter = line.meter = new NetworkMeter()
    async function tick() {
        if (line.ended || line.meter !== meter) return
        try {
            // @telnyx/webrtc 2.27.3 exposes the call's RTCPeerConnection
            // on peer.instance. An SDK change must never affect audio.
            const peer = line.call.peer?.instance
            if (!line.held && peer?.getStats) {
                const stats = await peer.getStats()
                if (line.ended || line.held || line.meter !== meter || line.call.peer?.instance !== peer) return
                const counters = meter.add(stats)
                if (counters) {
                    line.qualityView = estimateQuality(counters)
                    if (phone.session === line) showLineQuality(phone, line)
                }
            }
        } catch { /* Stats can disappear before the hangup event. */ }
        finally {
            if (!line.ended && line.meter === meter) line.qualityTimer = setTimeout(tick, 5000)
        }
    }
    line.qualityTimer = setTimeout(tick, 1000)
}

export async function finishQuality(phone, line) {
    clearTimeout(line.qualityTimer)
    const counters = line.meter?.counters()
    line.meter = null
    line.qualityView = null
    if (phone.practice || !counters || !phone.props.token_data.saveQuality) return
    const identity = line.incoming ? line.sid && {channel_sid: line.sid}
        : line.call.id && {rtc_id: line.call.id}
    if (!identity) return
    try {
        await phone.orm.call('connect.channel', 'telnyx_save_quality', [identity, counters], {silent: true})
    } catch { /* Diagnostics cannot delay call cleanup. */ }
}

export async function networkCheck(phone) {
    const client = phone.userAgent
    if (phone.practice || !client?.speedTest || !phone.sipRegistered || phone.session ||
        !phone.peers?.owner || phone.networkTestUntil > Date.now()) return null
    phone.networkTestUntil = Date.now() + 10000
    let timer
    try {
        const result = await Promise.race([
            client.speedTest(64 * 1024),
            new Promise(resolve => { timer = setTimeout(resolve, 8000) }),
        ])
        if (!result || client !== phone.userAgent || phone.session || !phone.sipRegistered || !phone.peers.owner) return null
        const up = Number(result.upKps)
        const down = Number(result.downKps)
        if (![up, down].every(value => Number.isFinite(value) && value > 0 && value <= 10000000)) return null
        return {up: Math.round(up), down: Math.round(down)}
    } catch {
        return null
    } finally {
        clearTimeout(timer)
    }
}
