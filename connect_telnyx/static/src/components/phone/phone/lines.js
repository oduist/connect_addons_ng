/** @odoo-module **/

export function isDialNumber(value) {
    return typeof value === "string" && /^(?:\+\d{1,15}|\d{1,18})$/.test(value)
}

export function contactNumber(label) {
    // A SIP display name may arrive before the directory lookup or without a number.
    return typeof label === 'string' && /^\+?[0-9]{1,18}$/.test(label.replace(/[\s().-]/g, '')) ? label : ''
}

export function microphoneConstraints(mode, audio = true) {
    if (audio === false || !["on", "off"].includes(mode)) return audio
    // Keep an explicit device selection. A preference must never block audio.
    return {...(typeof audio === "object" ? audio : {}), noiseSuppression: {ideal: mode === "on"}}
}

// After a microphone disappears the SDK tries only the device named "default".
// Firefox and Safari have no such device, although another one may be available.
export async function replaceMicrophone(call) {
    const stream = await navigator.mediaDevices.getUserMedia({audio: true})
    try {
        const {deviceId} = stream.getAudioTracks()[0].getSettings()
        // The public method hangs up the call if the device cannot be opened.
        // The SDK's own recovery uses this flag to report the error and keep the call.
        if (call._setAudioInDevice) await call._setAudioInDevice(deviceId, undefined, true)
        else await call.setAudioInDevice(deviceId)
    } finally {
        stream.getTracks().forEach(track => track.stop())
    }
    return Boolean(call.localStream?.getAudioTracks().some(track => track.readyState === 'live'))
}

// Mutable RTC objects never enter Owl state. Each call keeps its own audio
// element for its entire life, including a switch back from a consultation.
export class TelnyxLine {
    constructor(call, audio, number) {
        this.call = call
        this.audio = audio
        this.accepted = false
        this.ended = false
        this.held = false
        this.micMuted = false
        this.started = null
        const headers = (call.options.customHeaders || []).map(header =>
            [(header.name || '').replace(/^[xX]-/, ''), header.value])
        this.headers = new Map(headers)
        // A Map would silently keep the last of two identical SIP headers.
        this.coachHeaders = headers.filter(([name]) => name.toLowerCase() === 'connect-coach')
        this.number = number || this.headers.get('From') || call.options.remoteCallerNumber || ''
        this.callerId = {phoneNumber: this.number}
        this.isPartner = false
        call.options.remoteElement = audio.id
    }

    get incoming() {
        return this.originalIncoming ?? (this.call.direction === 'inbound')
    }

    // Click-to-call rings our browser, but it is the originating side of
    // the call, not an operator leg that can transfer an incoming caller.
    get callback() {
        return this.incoming && this.headers.get('autoAnswer') === 'yes'
    }

    // Attach replaces the SDK object under the same ID. The SDK answers
    // even an originally outbound leg, so retain its routing direction.
    bindRecovery(call) {
        if (!call.session || call.session !== this.call.session ||
            call.recoveredCallId !== this.call.id || call.session.calls?.[this.call.id] !== call) return false
        this.originalIncoming = this.incoming
        this.call = call
        call.options.remoteElement = this.audio.id
        return true
    }

    get sid() {
        return this.call.telnyxIDs?.telnyxCallControlId
    }

    get elapsed() {
        if (this.started === null) return ''
        return new Date(Math.max(0, Date.now() - this.started)).toISOString().substring(11, 19)
    }

    mute(flag = true) {
        if (flag) this.call.muteAudio()
        else this.call.unmuteAudio()
    }

    setOutput(enabled) {
        this.audio.muted = !enabled
        const stream = this.call.remoteStream
        if (enabled && stream && stream !== this.audio.srcObject) {
            this.audio.srcObject = stream
        }
    }

    async accept(other, micFilter) {
        const call = this.call
        // The bundled SDK takes inbound media constraints from the call
        // options. Its answer() argument only applies custom headers.
        if (micFilter) call.options.audio = microphoneConstraints(micFilter, call.options.audio)
        if (!other?.incoming || other.ended) return call.answer()
        const previous = other.call
        const remote = call.telnyxIDs?.telnyxSessionId
        const held = previous.telnyxIDs?.telnyxSessionId
        if (!other.accepted || !other.held || previous.state !== 'held' ||
            !call.session || call.session !== previous.session || !remote || !held || remote === held) {
            throw new Error('Cannot distinguish the two incoming calls.')
        }
        // ADR-070. The vendored SDK treats even an unrelated held inbound
        // dialog as a duplicate answer. Narrow its candidate list for the
        // duration of this answer only, keeping every other duplicate check.
        const candidates = call._getSessionInboundAnswerCalls
        if (typeof candidates !== 'function') return call.answer()
        const own = Object.hasOwn(call, '_getSessionInboundAnswerCalls')
        call._getSessionInboundAnswerCalls = function () {
            return candidates.call(this).filter(item => item !== previous || previous.state !== 'held')
        }
        try {
            return await call.answer()
        } finally {
            if (own) call._getSessionInboundAnswerCalls = candidates
            else delete call._getSessionInboundAnswerCalls
        }
    }

    disconnect() {
        return this.call.hangup()
    }

    sendDigits(key) {
        this.call.dtmf(key)
    }
}

export class PhoneLines {
    constructor() {
        this.active = null
        this.lines = new Map()
    }

    get other() {
        return [...this.lines.values()].find(line => line !== this.active)
    }

    get full() {
        return this.lines.size >= 2
    }

    nextAudioId() {
        const first = 'connect-telnyx-remote-audio'
        return this.active?.audio.id === first ? first + '-second' : first
    }

    attach(call, number) {
        if (this.full || this.lines.has(call.id)) return
        const line = new TelnyxLine(call, document.getElementById(this.nextAudioId()), number)
        this.lines.set(call.id, line)
        line.setOutput(false)
        return line
    }

    select(line) {
        if (line.ended || this.lines.get(line.call.id) !== line) return false
        if (this.active && this.active !== line) {
            if (!this.active.held) return false
            this.active.setOutput(false)
            this.active.mute()
        }
        this.active = line
        line.setOutput(!line.held)
        return true
    }

    remove(line) {
        if (this.lines.get(line.call.id) !== line) return false
        clearTimeout(line.answerTimeout)
        clearTimeout(line.captureTimer)
        line.ended = true
        line.setOutput(false)
        line.audio.srcObject = null
        this.lines.delete(line.call.id)
        if (this.active === line) this.active = null
        return true
    }
}
