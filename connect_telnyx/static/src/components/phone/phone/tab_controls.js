/** @odoo-module **/

import { isDialNumber } from "./lines"
import { PhoneTabs } from "./tabs"
import { _t } from "@web/core/l10n/translation"

const invite = new URL(location.href).searchParams.get("tnx_window")

export function startPhoneTabs(phone) {
    const s = phone.state
    const reset = () => {
        // The tab with audio can close before it reports the end of its call.
        if (s.remote) s.isDisplay = s.isDisplayLastState
        s.remote = null
        s.remoteElapsed = ""
        s.controlledBy = ""
        s.health.busy = false
        clearInterval(phone.peerClock)
        phone.peerClock = null
        phone.bus.trigger("busTraySetState", {isDisplay: s.isDisplay, inCall: false})
        phone._health("connecting")
    }

    const peer = phone.peers = new PhoneTabs(phone.props.token_data.scope, {
        acquired(popup) {
            reset()
            s.health.role = !peer.shared ? "single" : popup ? "window" : "owner"
            if (popup) {
                s.isDisplay = true
                document.title = _t("Connect Phone")
                document.body.classList.add("o_tnx_phone_window")
            }
            if (phone.practice) phone.initUserAgent()
            else if (navigator.onLine) phone.updateToken(true)
            else phone._health("offline")
        },
        busy() { return Boolean(phone.session || s.health.retrying || s.pendingNumber || phone.choosingDevice) },
        async relinquish() {
            const client = phone.userAgent
            phone.userAgent = null
            phone.sipRegistered = false
            clearTimeout(phone.registrationTimer)
            clearTimeout(phone.recoveryTimer)
            s.health.role = "peer"
            phone._health("connecting")
            if (client) {
                try {
                    await client.disconnect()
                } catch { /* The disconnected client no longer accepts calls. */ }
            }
        },
        lost: reset,
        unavailable() {
            phone.notification.add(_t("Could not switch phone windows. Check the browser's pop-up permissions."),
                {type: "warning"})
        },
        snapshot() {
            const line = phone.session
            const snap = {status: s.health.status, line: null}
            if (!line || line.ended) return snap
            // No provider identifiers, contact details, service codes or in-call digits.
            line.browserKey ||= crypto.randomUUID()
            // Replacing a waiting caller must invalidate queued switch commands.
            const other = phone.lines.other
            if (other) other.browserKey ||= crypto.randomUUID()
            snap.line = {
                otherId: other?.browserKey,
                id: line.browserKey, number: isDialNumber(line.number) ? line.number : "",
                incoming: s.inIncoming, accepted: line.accepted, started: line.started,
                held: s.isHeld, muted: s.isMicrophoneMute, controller: s.controlledBy,
                capture: s.capture ? {state: s.capture.state, supported: s.capture.supported} : null,
                pending: s.holdPending || s.switchPending || s.forwardPending || s.handoff,
                waiting: Boolean(phone.lines.other && !phone.lines.other.accepted),
                two: Boolean(other), joining: line.room?.stage === "waiting", consultation: Boolean(phone.consultation),
            }
            return snap
        },
        received(snapshot, popup) {
            const previous = s.remote
            const line = snapshot.line
            s.health.role = popup ? "companion" : "peer"
            s.health.busy = Boolean(line)
            phone._health(snapshot.status, popup ? _t("The separate phone window handles audio.")
                : _t("Another Odoo tab handles audio."))
            s.remote = line && {...line, mine: line.controller === peer.id}
            if (!previous && line) {
                s.isDisplayLastState = s.isDisplay
                s.isDisplay = true
            } else if (previous && !line) {
                s.isDisplay = s.isDisplayLastState
                s.phoneNumber = ""
                s.normalized = ""
                const input = phone.phoneInput()
                if (input) input.value = ""
                s.isContactList = false
            }
            // A page restored from the back-forward cache keeps the call but not its clock.
            if (previous?.id !== line?.id || previous?.started !== line?.started ||
                (line?.started && !phone.peerClock)) {
                clearInterval(phone.peerClock)
                phone.peerClock = null
                s.remoteElapsed = ""
                if (line?.started) {
                    const tick = () => {
                        s.remoteElapsed = new Date(Math.max(0, Date.now() - line.started)).toISOString().slice(11, 19)
                    }
                    tick()
                    phone.peerClock = setInterval(tick, 1000)
                }
            }
            if (Boolean(previous) !== Boolean(line)) {
                phone.bus.trigger("busTraySetState", {isDisplay: s.isDisplay, inCall: Boolean(line)})
            }
        },
        peerClosed(id) {
            if (s.controlledBy === id) {
                s.controlledBy = ""
                if (phone.session) s.isDisplay = true
                peer.publish()
            }
        },
        async control(command, number, from) {
            if (command === "practice" && phone.practice && !phone.session) {
                phone.userAgent.incoming()
                return
            }
            if (command === "dial" && !phone.session && (phone.practice || phone.sipRegistered)
                    && isDialNumber(number)) {
                s.isDisplayLastState = s.isDisplay
                phone.makeCall({phone: number})
                if (phone.session) s.controlledBy = from
                return
            }
            const line = phone.session
            if (!line || line.ended || s.handoff || s.forwardPending) return
            if (command === "claim" || (command === "answer" && s.inIncoming)) {
                s.controlledBy = from
                if (command === "answer") phone._onClickAcceptIncoming()
                return
            }
            if (s.controlledBy !== from || s.holdPending || s.switchPending) return
            if (command === "end") phone._onClickEndCall()
            if (command === "return") {
                s.controlledBy = ""
                s.isDisplay = true
            }
            if (!line.accepted) return
            if (command === "record" || command === "stopRecording") {
                return phone._record(command === "record")
            }
            if (command === "mute" && !s.isMicrophoneMute || command === "unmute" && s.isMicrophoneMute) {
                phone._onClickMicrophoneMute()
            }
            if (command === "hold" && !s.isHeld || command === "resume" && s.isHeld) {
                await phone._onClickHold()
            }
            if (command === "switch" && phone.lines.other && !phone.consultation &&
                line.room?.stage !== "waiting") await phone._switchLine()
        },
    })
    peer.start(invite)
    return peer
}
