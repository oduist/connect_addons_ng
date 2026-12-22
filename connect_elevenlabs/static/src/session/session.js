/** @odoo-module **/

import { Component, onWillUnmount, useEffect, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { _t } from "@web/core/l10n/translation";

function format(value) {
    const match = /^(pcm|ulaw)_(8000|16000|22050|24000|44100|48000)$/.exec(value);
    if (!match) {
        throw new Error("Unsupported conversation audio format");
    }
    return { law: match[1] === "ulaw", rate: Number(match[2]) };
}

// G.711 µ-law for phone agents and signed little-endian PCM for browser agents.
function compress(sample) {
    const sign = sample < 0 ? 128 : 0;
    const value = Math.min(32635, Math.abs(sample)) + 132;
    const exponent = Math.max(0, Math.floor(Math.log2(value)) - 7);
    return ~(sign | (exponent << 4) | ((value >> (exponent + 3)) & 15)) & 255;
}

function expand(byte) {
    const code = ~byte & 255;
    const value = (((code & 15) * 8 + 132) << ((code & 112) >> 4)) - 132;
    return code & 128 ? -value : value;
}

export function encodeFrame(samples, sourceRate, target) {
    const ratio = sourceRate / target.rate;
    const length = Math.round(samples.length / ratio);
    const bytes = new Uint8Array(length * (target.law ? 1 : 2));
    const data = new DataView(bytes.buffer);
    for (let i = 0; i < length; i++) {
        const start = Math.floor(i * ratio);
        const end = Math.min(samples.length, Math.max(start + 1, Math.floor((i + 1) * ratio)));
        let total = 0;
        for (let j = start; j < end; j++) {
            total += samples[j];
        }
        const sample = Math.round(Math.max(-1, Math.min(1, total / (end - start))) * 32767);
        if (target.law) {
            bytes[i] = compress(sample);
        } else {
            data.setInt16(i * 2, sample, true);
        }
    }
    return btoa(String.fromCharCode(...bytes));
}

export function decodeFrame(base64, source) {
    const bytes = Uint8Array.from(atob(base64), c => c.charCodeAt(0));
    const data = new DataView(bytes.buffer);
    const samples = new Float32Array(Math.floor(bytes.length / (source.law ? 1 : 2)));
    for (let i = 0; i < samples.length; i++) {
        samples[i] = (source.law ? expand(bytes[i]) : data.getInt16(i * 2, true)) / 32768;
    }
    return samples;
}

export class AgentSession extends Component {
    static template = "connect_elevenlabs.AgentSession";
    static props = { "*": true };

    setup() {
        this.orm = useService("orm");
        this.agent = this.props.action.params;
        this.log = useRef("log");
        this.epoch = 0;
        this.players = new Set();
        this.state = useState({
            active: false, mode: "chat", busy: false, text: "", turns: [],
            status: _t("Ready"), consent: false, muted: false, turnId: null,
        });
        useEffect(() => {
            if (this.log.el) {
                this.log.el.scrollTop = this.log.el.scrollHeight;
            }
        }, () => [this.state.turns.length]);
        onWillUnmount(() => this.close());
    }

    call(method, args = [], kwargs = {}) {
        return this.orm.call("connect.elevenlabs_agent", method, [[this.agent.agent], ...args], kwargs);
    }

    add(role, text) {
        if (text) {
            this.state.turns.push({ id: this.state.turns.length, role, text });
        }
    }

    async start() {
        if (this.state.busy || this.state.active || !this.state.consent) {
            return;
        }
        const epoch = ++this.epoch;
        Object.assign(this.state, { busy: true, turns: [], status: _t("Connecting…") });
        try {
            if (this.state.mode === "chat") {
                const uid = await this.call("session_chat");
                if (epoch === this.epoch) {
                    this.uid = uid;
                    Object.assign(this.state, { active: true, busy: false, status: _t("Connected") });
                }
            } else {
                await this.startVoice(epoch);
            }
        } catch {
            if (epoch === this.epoch) {
                this.close(_t("Could not start. Check the connection, agent and microphone permissions."));
            }
        }
    }

    async send() {
        const message = this.state.text.trim();
        if (!message || this.state.busy || !this.state.active) {
            return;
        }
        const epoch = this.epoch;
        this.add("user", message);
        Object.assign(this.state, { text: "", busy: true, status: _t("Waiting for the agent…") });
        try {
            let turn = await this.call("session_turn", [this.uid], { message });
            for (let i = 0; i < 180 && turn.status === "in_progress" && epoch === this.epoch; i++) {
                this.state.turnId = turn.turn_id;
                await new Promise(resolve => setTimeout(resolve, 750));
                if (epoch !== this.epoch) {
                    return;
                }
                turn = await this.call("session_turn", [this.uid], { turn_id: turn.turn_id });
            }
            if (epoch === this.epoch) {
                this.add("agent", turn.text);
                this.state.status = turn.status === "completed" ? _t("Connected") : turn.status;
                if (turn.status === "in_progress" || turn.status === "requires_action") {
                    this.close(_t("Check the conversation in ElevenLabs before continuing."));
                }
            }
        } catch {
            if (epoch === this.epoch) {
                this.close(_t("Delivery uncertain. Check the conversation before sending again."));
            }
        } finally {
            if (epoch === this.epoch) {
                Object.assign(this.state, { busy: false, turnId: null });
            }
        }
    }

    async stopTurn() {
        const id = this.state.turnId;
        if (id) {
            this.epoch++;
            try {
                await this.call("session_turn", [this.uid], { turn_id: id, stop: true });
                Object.assign(this.state, { busy: false, turnId: null, status: _t("Turn stopped") });
            } catch {
                this.close(_t("Unable to confirm that the turn stopped."));
            }
        }
    }

    async startVoice(epoch) {
        const context = this.audio = new AudioContext();
        await context.resume();
        await context.audioWorklet.addModule("/connect_elevenlabs/static/src/session/worklet.js");
        if (epoch !== this.epoch) {
            return;
        }
        const mic = await navigator.mediaDevices.getUserMedia({
            audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true },
        });
        if (epoch !== this.epoch) {
            mic.getTracks().forEach(track => track.stop());
            return;
        }
        this.mic = mic;
        const connection = await this.call("session_voice");
        if (epoch !== this.epoch) {
            return;
        }
        this.input = format(connection.input);
        this.output = format(connection.output);
        const socket = this.socket = new WebSocket(connection.url);
        this.openTimeout = setTimeout(() => {
            if (epoch === this.epoch && !this.state.active) {
                this.close(_t("Voice connection timed out."));
            }
        }, 20000);
        socket.onopen = () => {
            if (epoch !== this.epoch) {
                return;
            }
            socket.send(JSON.stringify({ type: "conversation_initiation_client_data" }));
            const capture = this.capture = new AudioWorkletNode(context, "connect-elevenlabs-input");
            context.createMediaStreamSource(mic).connect(capture);
            capture.connect(context.destination);
            capture.port.onmessage = ({ data }) => {
                if (!this.state.muted && socket.readyState === WebSocket.OPEN && socket.bufferedAmount < 256000) {
                    socket.send(JSON.stringify({ user_audio_chunk: encodeFrame(data, context.sampleRate, this.input) }));
                }
            };
            Object.assign(this.state, { active: true, busy: false, status: _t("Microphone on") });
        };
        socket.onmessage = ({ data }) => {
            if (epoch !== this.epoch) {
                return;
            }
            try {
                this.onEvent(JSON.parse(data));
            } catch {
                this.close(_t("Unsupported agent event or audio format."));
            }
        };
        socket.onclose = socket.onerror = () => {
            if (epoch === this.epoch) {
                this.close(_t("Voice session closed."));
            }
        };
    }

    onEvent(event) {
        switch (event.type) {
            case "conversation_initiation_metadata": {
                const info = event.conversation_initiation_metadata_event;
                this.input = format(info.user_input_audio_format);
                this.output = format(info.agent_output_audio_format);
                break;
            }
            case "ping":
                this.socket.send(JSON.stringify({ type: "pong", event_id: event.ping_event.event_id }));
                break;
            case "interruption":
                this.cancelAudio();
                break;
            case "audio": {
                const samples = decodeFrame(event.audio_event.audio_base_64, this.output);
                const buffer = this.audio.createBuffer(1, samples.length, this.output.rate);
                buffer.copyToChannel(samples, 0);
                const player = this.audio.createBufferSource();
                player.buffer = buffer;
                player.connect(this.audio.destination);
                this.players.add(player);
                player.onended = () => this.players.delete(player);
                const start = Math.max(this.audio.currentTime, this.nextAudio || 0);
                player.start(start);
                this.nextAudio = start + buffer.duration;
                break;
            }
            case "user_transcript":
                this.add("user", event.user_transcription_event.user_transcript);
                break;
            case "agent_response":
                this.add("agent", event.agent_response_event.agent_response);
                break;
            case "client_tool_call":
                this.socket.send(JSON.stringify({
                    type: "client_tool_result", tool_call_id: event.client_tool_call.tool_call_id,
                    result: "Client tools are unavailable in this session.", is_error: true,
                }));
                break;
        }
    }

    toggleMic() {
        this.state.muted = !this.state.muted;
        this.mic.getAudioTracks().forEach(track => track.enabled = !this.state.muted);
        this.state.status = this.state.muted ? _t("Muted") : _t("Microphone on");
    }

    cancelAudio() {
        this.players.forEach(player => player.stop());
        this.players.clear();
        this.nextAudio = 0;
    }

    close(status = _t("Session ended")) {
        this.epoch++;
        clearTimeout(this.openTimeout);
        this.cancelAudio();
        this.socket?.close();
        this.capture?.disconnect();
        this.mic?.getTracks().forEach(track => track.stop());
        this.audio?.close().catch(() => {});
        this.socket = this.capture = this.audio = this.mic = null;
        Object.assign(this.state, { active: false, busy: false, muted: false, turnId: null, consent: false, status });
    }
}
registry.category("actions").add("connect_elevenlabs.session", AgentSession);
