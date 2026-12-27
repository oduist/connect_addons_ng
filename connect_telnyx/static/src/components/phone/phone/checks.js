/** @odoo-module **/

const { onWillUnmount } = owl.hooks;
const { useExternalListener } = owl.hooks;
const { useState } = owl.hooks;
import { Dialog } from "@web/core/dialog/dialog"
import { _t } from "@web/core/l10n/translation"
import { microphoneConstraints } from "./lines"

export class PhoneChecks extends Dialog {
    static bodyTemplate = "connect_telnyx.PhoneChecks"
    static renderFooter = false
    static size = "modal-md"
    static props = {
        close: Function, health: Object, bus: Object, retry: Function,
        network: Function, saveQuality: Boolean,
        micFilter: {type: String, optional: true},
        incoming: Function, desktop: Function, practice: Boolean, separate: Function,
    }

    setup() {
        super.setup()
        this.title = _t("Phone checks")
        // OWL 1 observes a state for its own component only. The phone reports each change.
        this.health = this.props.health
        useExternalListener(this.props.bus, "busPhonePatched", () => this.render())
        this.state = useState({checking: false, level: 0, message: "", outputError: false,
            testing: false, speed: null, testFailed: false, noise: null})
        this.secure = window.isSecureContext
        this.supported = Boolean(window.RTCPeerConnection)
        this.notify = this.secure && "Notification" in window
        this.picture = Boolean(window.documentPictureInPicture?.requestWindow)
        this.speaker = new Audio("/connect_telnyx/static/src/sounds/beep.mp3")
        onWillUnmount(() => {
            this.closed = true
            this.speaker.pause()
            this.stop()
        })
    }

    stop() {
        clearInterval(this.interval)
        for (const track of this.stream?.getTracks() || []) track.stop()
        this.stream = null
        this.context?.close().catch(() => {})
        this.context = null
        this.state.checking = false
    }

    async testNetwork() {
        if (this.props.practice || this.state.testing || this.health.busy) return
        Object.assign(this.state, {testing: true, speed: null, testFailed: false})
        const speed = await this.props.network()
        if (!this.closed) Object.assign(this.state, {testing: false, speed, testFailed: !speed})
    }

    async testMicrophone() {
        if (this.state.checking || this.health.busy) return
        this.state.noise = null
        this.state.checking = true
        this.state.level = 0
        this.state.message = _t("Allow microphone access and speak for three seconds.")
        try {
            if (!navigator.mediaDevices?.getUserMedia || !window.AudioContext) {
                this.state.message = _t("Open this site over HTTPS in a browser with microphone support.")
                return this.stop()
            }
            this.context = new AudioContext()
            await this.context.resume()
            if (this.closed) return
            this.stream = await navigator.mediaDevices.getUserMedia({
                audio: microphoneConstraints(this.props.micFilter), video: false,
            })
            if (this.closed || this.health.busy) {
                this.state.message = _t("Microphone check stopped for a call.")
                return this.stop()
            }
            const filter = this.stream.getAudioTracks()[0]?.getSettings?.().noiseSuppression
            this.state.noise = typeof filter === "boolean" ? (filter ? _t("On") : _t("Off")) : _t("Not reported")
            const analyser = this.context.createAnalyser()
            analyser.fftSize = 1024
            this.context.createMediaStreamSource(this.stream).connect(analyser)
            const samples = new Uint8Array(analyser.fftSize)
            let peak = 0
            const deadline = Date.now() + 3000
            this.interval = setInterval(() => {
                if (this.health.busy) {
                    this.state.message = _t("Microphone check stopped for a call.")
                    return this.stop()
                }
                analyser.getByteTimeDomainData(samples)
                let input = 0
                for (const v of samples) input = Math.max(input, Math.abs(v - 128))
                this.state.level = Math.min(input * 3, 100)
                peak = Math.max(peak, input)
                if (Date.now() >= deadline) {
                    this.state.message = peak >= 2 ? _t("Sound detected. Microphone released.")
                        : _t("No sound detected. Check the selected input and its mute switch.")
                    this.stop()
                }
            }, 70)
        } catch (e) {
            this.stop()
            // Some Chromium builds report NotSupportedError on a denied site.
            let denied = e.name === "NotAllowedError" || e.name === "PermissionDeniedError"
            try {
                denied ||= (await navigator.permissions.query({name: "microphone"})).state === "denied"
            } catch { /* Microphone permission queries are optional. */ }
            this.state.message = denied
                ? _t("Access denied. Allow the microphone for this site and try again.")
                : e.name === "NotFoundError" ? _t("No microphone found. Connect a microphone and try again.")
                    : _t("Cannot use the microphone. Check whether another application is using it.")
        }
    }

    async play() {
        this.state.outputError = false
        try {
            this.speaker.currentTime = 0
            await this.speaker.play()
        } catch {
            this.state.outputError = true
        }
    }

    incoming() {
        this.props.close()
        this.props.incoming()
    }

    separate() {
        this.props.separate()
        this.props.close()
    }
}
