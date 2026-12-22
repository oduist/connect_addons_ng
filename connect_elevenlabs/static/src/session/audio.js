/** @odoo-module **/

export function parseFormat(value) {
    const match = /^(pcm|ulaw)_(8000|16000|22050|24000|44100|48000)$/.exec(value);
    if (!match || (match[1] === "ulaw" && match[2] !== "8000")) {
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
    if (!source.law && bytes.length % 2) {
        throw new Error("Truncated PCM frame");
    }
    const data = new DataView(bytes.buffer);
    const samples = new Float32Array(Math.floor(bytes.length / (source.law ? 1 : 2)));
    for (let i = 0; i < samples.length; i++) {
        samples[i] = (source.law ? expand(bytes[i]) : data.getInt16(i * 2, true)) / 32768;
    }
    return samples;
}

// When the caller interrupts playback the agent can replace the last
// response with just the words that were actually spoken.
export function correctResponse(turns, correction) {
    for (let i = turns.length - 1; i >= 0; i--) {
        const turn = turns[i];
        if (turn.role === "agent" && turn.text === correction.original_agent_response) {
            turn.text = correction.corrected_agent_response;
            return;
        }
    }
}
