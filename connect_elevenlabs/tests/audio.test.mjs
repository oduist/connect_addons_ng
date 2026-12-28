import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

import { correctResponse, decodeFrame, encodeFrame, parseFormat } from "../static/src/session/audio.js";
import { telephoneWav } from "../static/src/catalog/hold.js";

test("queue export writes an 8 kHz mono PCM WAV and mixes both channels", () => {
    const channels = [[-1, 0, 0.75, 1], [-1, 0.5, -0.75, 1]];
    const data = Buffer.from(telephoneWav({
        numberOfChannels: 2, sampleRate: 8000, length: 4, getChannelData: i => channels[i],
    }));
    assert.equal(data.toString("ascii", 0, 4), "RIFF");
    assert.equal(data.readUInt32LE(4), data.length - 8);
    assert.equal(data.toString("ascii", 8, 16), "WAVEfmt ");
    assert.equal(data.readUInt16LE(20), 1);
    assert.equal(data.readUInt16LE(22), 1);
    assert.equal(data.readUInt32LE(24), 8000);
    assert.equal(data.readUInt16LE(34), 16);
    assert.equal(data.readUInt32LE(40), 8);
    assert.deepEqual([44, 46, 48, 50].map(i => data.readInt16LE(i)), [-32768, 8192, 0, 32767]);
    assert.throws(() => telephoneWav({ sampleRate: 44100, length: 10, numberOfChannels: 1 }));
});


test("the microphone worklet keeps partial blocks and emits exact 20 ms frames", () => {
    const source = readFileSync(new URL("../static/src/session/worklet.js", import.meta.url), "utf8");
    for (const sampleRate of [44100, 48000]) {
        const frames = [];
        let processor;
        runInNewContext(source, {
            sampleRate,
            registerProcessor: (name, constructor) => {
                assert.equal(name, "connect-elevenlabs-input");
                processor = new constructor();
            },
            AudioWorkletProcessor: class {
                port = { postMessage: data => frames.push(Array.from(data)) };
            },
        });
        assert.ok(processor.process([]));
        for (let index = 0; index < sampleRate; index += 128) {
            const samples = Float32Array.from({ length: Math.min(128, sampleRate - index) }, (_, i) => index + i);
            assert.ok(processor.process([[samples]]));
        }
        assert.equal(frames.length, 50);
        assert.equal(frames[0].length, sampleRate / 50);
        assert.deepEqual(frames.flat(), Array.from({ length: sampleRate }, (_, i) => i));
    }
});

test("negotiated PCM rates keep duration and sample order", () => {
    for (const source of [44100, 48000]) {
        const microphone = Float32Array.from({ length: source / 50 },
            (_, i) => Math.sin(2 * Math.PI * 200 * i / source) * 0.6);
        for (const rate of [8000, 16000, 22050, 24000, 44100, 48000]) {
            const format = parseFormat("pcm_" + rate);
            const decoded = decodeFrame(encodeFrame(microphone, source, format), format);
            assert.equal(decoded.length, rate / 50);
            for (let i = 0; i < decoded.length; i++) {
                const expected = Math.sin(2 * Math.PI * 200 * i / rate) * 0.6;
                assert.ok(Math.abs(decoded[i] - expected) < 0.05);
            }
        }
    }
});

test("G.711 mu-law and PCM silence, clipping and byte order", () => {
    const law = parseFormat("ulaw_8000");
    const pcm = parseFormat("pcm_8000");
    const samples = new Float32Array([-2, 0, 2]);
    assert.deepEqual([...Buffer.from(encodeFrame(samples, 8000, law), "base64")], [0, 255, 128]);
    assert.deepEqual([...decodeFrame("AP+A", law)], [-32124 / 32768, 0, 32124 / 32768]);
    assert.deepEqual([...Buffer.from(encodeFrame(samples, 8000, pcm), "base64")], [1, 128, 0, 0, 255, 127]);
    assert.throws(() => decodeFrame("AA==", pcm), /Truncated PCM/);
    for (const invalid of ["pcm_1000", "mp3_44100_128", "ulaw_16000", "pcm_16000_extra"]) {
        assert.throws(() => parseFormat(invalid));
    }
});

function voiceSession(globals) {
    const source = readFileSync(new URL("../static/src/session/session.js", import.meta.url), "utf8")
        .replace(/^(?:import|const \{ \w+ \} = owl).*$/gm, "").replace("export class", "class");
    const Session = runInNewContext(source + "\nAgentSession;", {
        Component: class {}, registry: { category: () => ({ add() {} }) }, _t: text => text,
        clearTimeout() {}, WebSocket: { OPEN: 1 }, encodeFrame, decodeFrame, parseFormat, correctResponse, ...globals,
    });
    return Object.assign(Object.create(Session.prototype), {
        epoch: 1, players: new Set(), state: { muted: false }, interrupted: -1,
    });
}

test("late audio of an interrupted response is not played", () => {
    let played = 0;
    const session = voiceSession();
    session.output = parseFormat("pcm_16000");
    session.audio = {
        currentTime: 0, createBuffer: () => ({ copyToChannel() {}, duration: 1 }),
        createBufferSource: () => ({ connect() {}, start: () => played++, stop() {} }),
    };
    const audio = event_id => session.onEvent({ type: "audio", audio_event: { event_id, audio_base_64: "AAA=" } });
    audio(1);
    session.onEvent({ type: "interruption", interruption_event: { event_id: 3 } });
    assert.equal(session.players.size, 0);
    audio(2);
    assert.equal(played, 1);
    audio(3);
    audio(4);
    assert.equal(played, 3);
});

test("a muted microphone sends silence", () => {
    const sent = [];
    const session = voiceSession({ AudioWorkletNode: class { port = {}; connect() {} } });
    session.input = parseFormat("pcm_16000");
    session.audio = { sampleRate: 16000, createMediaStreamSource: () => ({ connect() {} }) };
    session.socket = { readyState: 1, bufferedAmount: 0, send: data => sent.push(JSON.parse(data).user_audio_chunk) };
    session.startCapture();
    const data = new Float32Array(320).fill(0.5);
    session.capture.port.onmessage({ data });
    session.state.muted = true;
    session.capture.port.onmessage({ data });
    const [spoken, muted] = sent.map(chunk => Buffer.from(chunk, "base64"));
    assert.ok(spoken.some(byte => byte));
    assert.equal(muted.length, 640);
    assert.ok(muted.every(byte => byte === 0));
});

test("an interruption corrects only the last matching agent response", () => {
    const turns = [
        { role: "agent", text: "Hello there" },
        { role: "agent", text: "Hello there" },
        { role: "user", text: "Hello there" },
    ];
    correctResponse(turns, { original_agent_response: "Hello there", corrected_agent_response: "Hello" });
    correctResponse(turns, { original_agent_response: "Missing", corrected_agent_response: "Other" });
    assert.deepEqual(turns.map(turn => turn.text), ["Hello there", "Hello", "Hello there"]);
});
