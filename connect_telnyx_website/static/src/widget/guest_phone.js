/** @odoo-module **/

// A page can contain several call blocks. Only the active one owns the microphone.
let currentPhone;
const MISSED = ["busy", "no-answer", "failed"];
const TERMINAL = ["hangup", "destroy", "purge"];
// The SDK keeps an answered call when its microphone disappears.
const MICROPHONE = [42001, 42002, 42003];

async function post(action, ticket, signal, pin) {
    const body = new URLSearchParams({ csrf_token: window.odoo.csrf_token });
    if (action === "desk") {
        body.set("pin", pin);
    }
    if (ticket) {
        body.set("ticket", ticket);
    }
    const response = await fetch(`/telnyx/website/${action}`, {
        method: "POST",
        body,
        signal,
        cache: "no-store",
    });
    if (!response.ok) {
        throw new Error("Website call request failed");
    }
    return response.json();
}

function release(stream) {
    stream?.getTracks().forEach((track) => track.stop());
}

export class GuestPhone {
    constructor(audio, update) {
        this.audio = audio;
        this.update = update;
        this.abort = new AbortController();
    }

    async start(loadSDK, pin) {
        if (currentPhone) {
            this.update("occupied");
            return;
        }
        currentPhone = this;
        let session;
        if (!window.isSecureContext || !window.RTCPeerConnection || !navigator.mediaDevices?.getUserMedia) {
            this.stop("unsupported");
            return;
        }
        if (pin !== undefined) {
            this.update("checking");
            try {
                session = await post("desk", null, this.abort.signal, pin);
                pin = undefined;
            } catch {
                this.stop("failed");
                return;
            }
            if (this.finished) {
                return;
            }
            if (!session.ticket || !session.token) {
                this.stop(["invalid_pin", "rate"].includes(session.error) ? session.error : "failed");
                return;
            }
        }
        this.update("microphone");
        try {
            const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
            if (this.finished) {
                release(stream);
                return;
            }
            this.stream = stream;
        } catch {
            this.stop("denied");
            return;
        }
        this.update("connecting");
        this.timeout = setTimeout(() => this.stop("no-answer"), 45000);
        try {
            await loadSDK();
            if (this.finished) {
                return;
            }
            const result = session || await post("session", null, this.abort.signal);
            if (this.finished) {
                return;
            }
            if (!result.token || !result.ticket) {
                this.stop(result.error === "rate" ? "rate" : "failed");
                return;
            }
            this.ticket = result.ticket;
            const client = new window.TelnyxWebRTC.TelnyxRTC({
                login_token: result.token,
                hangupOnBeforeUnload: false,
            });
            this.client = client;
            // A reload ended the previous call. Resuming its session fails the new one.
            client.clearReconnectToken();
            client.remoteElement = this.audio;
            client.on("telnyx.ready", () => this.invite());
            client.on("telnyx.error", (event) => {
                if (this.connected && !this.replacing && event.callId && event.recoverable === undefined
                        && MICROPHONE.includes(event.error?.code)) {
                    this.replaceMicrophone();
                    return;
                }
                if ((event.error || event).fatal !== false) {
                    this.stop("failed");
                }
            });
            client.on("telnyx.notification", (event) => {
                if (event.type === "callUpdate" && !this.finished) {
                    this.onCall(event.call);
                }
            });
            await client.connect();
        } catch {
            this.stop("failed");
        }
    }

    async invite() {
        if (this.requested || this.finished) {
            return;
        }
        this.requested = true;
        try {
            const result = await post("invite", this.ticket, this.abort.signal);
            if (this.finished) {
                return;
            }
            if (!result.invite) {
                this.stop("failed");
                return;
            }
            this.nonce = result.invite;
            const candidates = this.pending || [];
            this.pending = [];
            const match = candidates.find(({ nonce }) => nonce === this.nonce);
            for (const candidate of candidates) {
                if (candidate !== match && !TERMINAL.includes(candidate.call.state)) {
                    Promise.resolve(candidate.call.hangup()).catch(() => {});
                }
            }
            if (match) {
                if (TERMINAL.includes(match.call.state)) {
                    this.call = match.call;
                }
                this.onCall(match.call);
            }
        } catch {
            this.stop("failed");
        }
    }

    onCall(call) {
        if (call.state === "ringing" && call.direction === "inbound" && !this.call) {
            const headers = (call.options.customHeaders || []).filter(
                (header) => header.name?.toLowerCase() === "x-connect-website"
            );
            if (!this.requested || headers.length !== 1) {
                call.hangup();
                return;
            }
            // The SIP invitation can beat the HTTP response that confirms it.
            if (!this.nonce) {
                this.pending ??= [];
                if (this.pending.some((item) => item.call === call)) return;
                if (this.pending.length >= 8) {
                    call.hangup();
                    return;
                }
                this.pending.push({ call, nonce: headers[0].value });
                return;
            }
            if (headers[0].value !== this.nonce) {
                call.hangup();
                return;
            }
            this.call = call;
            call.options.localStream = this.stream;
            call.options.remoteElement = this.audio;
            call.answer().catch(() => this.stop("failed"));
            return;
        }
        if (call.recoveredCallId && call.recoveredCallId === this.call?.id) {
            // After a network change the SDK continues the same call in a new object.
            this.call = call;
        }
        if (call !== this.call) {
            if (call.state === "ringing" && call.direction === "inbound") {
                call.hangup();
            }
            return;
        }
        if (call.state === "active" && !this.connected) {
            this.connected = true;
            clearTimeout(this.timeout);
            this.update("connected");
            this.checkState();
        }
        if (TERMINAL.includes(call.state)) {
            const reason = call.causeCode === 17 ? "busy" : "no-answer";
            this.stop(this.outcome || (this.connected ? "ended" : reason));
            if (this.connected && !this.answered) {
                // The WebRTC hangup can beat the carrier's final status callback.
                // Release the microphone first and only refine the displayed reason.
                this.poll = setTimeout(() => this.checkOutcome(), 850);
            }
        }
    }

    async replaceMicrophone() {
        // The SDK tries only the device named "default", which Firefox and Safari lack.
        this.replacing = true;
        let stream;
        try {
            stream = await navigator.mediaDevices.getUserMedia({ audio: true });
            if (!this.finished) {
                await this.call.setAudioInDevice(stream.getAudioTracks()[0].getSettings().deviceId);
            }
            // The call can end while the browser asks for access. Keep its outcome check.
            if (!this.finished && !this.call.localStream?.getAudioTracks().some((track) => track.readyState === "live")) {
                this.stop("failed");
            }
        } catch {
            if (!this.finished) {
                this.stop("failed");
            }
        } finally {
            release(stream);
            this.replacing = false;
        }
    }

    async checkState() {
        // The guest leg can be active while the company still has the call on hold.
        try {
            const { state } = await post("state", this.ticket, this.abort.signal);
            if (this.finished) {
                return;
            }
            if (state === "answered") {
                this.answered = true;
                this.outcome = null;
                this.update("active");
                return;
            }
            if (state === "waiting" || state === "active") {
                this.update(state);
            }
            // A menu can ring a queue later. Keep the media alive for the
            // announcement or overflow route even after a queue timeout.
            this.outcome = MISSED.includes(state) ? state : null;
            if (this.outcome) {
                this.update("active");
            }
        } catch {
            // Voice and DTMF remain usable through a temporary HTTP failure.
        }
        if (!this.finished) {
            this.poll = setTimeout(() => this.checkState(), 2000);
        }
    }

    async checkOutcome() {
        const request = new AbortController();
        this.finalRequest = request;
        const timeout = setTimeout(() => request.abort(), 3000);
        try {
            const { state } = await post("state", this.ticket, request.signal);
            if (!request.signal.aborted && state === "answered") {
                this.update("ended");
            } else if (!request.signal.aborted && MISSED.includes(state)) {
                this.update(state);
            }
        } catch {
            // A disconnected browser can still show the local end-of-call state.
        } finally {
            clearTimeout(timeout);
        }
    }

    mute(muted) {
        if (muted) {
            this.call.muteAudio();
        } else {
            this.call.unmuteAudio();
        }
    }

    stop(reason = "ended") {
        clearTimeout(this.poll);
        this.finalRequest?.abort();
        if (this.finished) {
            return;
        }
        this.finished = true;
        this.abort.abort();
        clearTimeout(this.timeout);
        if (currentPhone === this) {
            currentPhone = null;
        }
        for (const { call } of this.pending || []) {
            if (!TERMINAL.includes(call.state)) Promise.resolve(call.hangup()).catch(() => {});
        }
        this.pending = [];
        const call = this.call;
        if (call && !TERMINAL.includes(call.state)) {
            Promise.resolve(call.hangup()).catch(() => {});
        }
        release(this.stream);
        if (call?.localStream !== this.stream) {
            release(call?.localStream);
        }
        this.audio.srcObject = null;
        Promise.resolve(this.client?.disconnect()).catch(() => {});
        this.update(reason);
    }
}
