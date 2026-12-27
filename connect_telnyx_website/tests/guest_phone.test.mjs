// Run with node --test connect_telnyx_website/tests/guest_phone.test.mjs (Node 22+).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { runInNewContext } from "node:vm";
import { GuestPhone } from "../static/src/widget/guest_phone.js";

function fixture(t) {
    const phases = [];
    const listeners = {};
    const track = { stop: t.mock.fn() };
    const stream = { getTracks: () => [track] };
    const client = {
        on: (name, cb) => { listeners[name] = cb; },
        connect: t.mock.fn(),
        disconnect: t.mock.fn(),
        clearReconnectToken: t.mock.fn(),
    };
    globalThis.window = {
        isSecureContext: true,
        RTCPeerConnection: class {},
        odoo: { csrf_token: "site" },
        TelnyxWebRTC: { TelnyxRTC: class { constructor() { return client; } } },
    };
    Object.defineProperty(navigator, "mediaDevices", {
        configurable: true, value: { getUserMedia: t.mock.fn(async () => stream) },
    });
    const requests = [];
    const progress = { state: "waiting" };
    t.mock.method(globalThis, "fetch", async (url, opts) => {
        requests.push([url, opts.body.toString()]);
        const result = {
            session: { ticket: "ticket", token: "jwt" },
            invite: { invite: "unique" },
            state: progress,
        }[url.split("/").at(-1)];
        return { ok: true, json: async () => result };
    });
    const phone = new GuestPhone({}, (phase) => phases.push(phase));
    const call = (value) => ({
        state: "ringing", direction: "inbound",
        options: { customHeaders: [{ name: "X-Connect-Website", value }] },
        answer: t.mock.fn(async () => {}), hangup: t.mock.fn(),
        muteAudio: t.mock.fn(), unmuteAudio: t.mock.fn(),
    });
    t.after(() => phone.stop());
    return { phone, phases, client, listeners, call, requests, track, stream, progress };
}

test("denied permission does not load the SDK or request a guest session", async (t) => {
    const { phone, phases, requests } = fixture(t);
    navigator.mediaDevices.getUserMedia = async () => { throw new Error("blocked"); };
    const loadSDK = t.mock.fn();
    await phone.start(loadSDK);
    assert.deepEqual(phases, ["microphone", "denied"]);
    assert.equal(loadSDK.mock.callCount(), 0);
    assert.deepEqual(requests, []);
});

test("cancel and competing widgets release late microphone grants", async (t) => {
    const { phone, phases, track, stream, requests } = fixture(t);
    const grant = Promise.withResolvers();
    navigator.mediaDevices.getUserMedia = () => grant.promise;
    const start = phone.start();
    await new GuestPhone({}, (state) => phases.push(state)).start();
    phone.stop();
    grant.resolve(stream);
    await start;
    assert.deepEqual(phases, ["microphone", "occupied", "ended"]);
    assert.equal(track.stop.mock.callCount(), 1);
    assert.deepEqual(requests, []);
});

test("an early inbound call waits for exactly one server invitation", async (t) => {
    const { phone, phases, listeners, client, call, requests, track, stream } = fixture(t);
    await phone.start(async () => {});
    const unwanted = call("unique");
    phone.onCall(unwanted);
    assert.equal(unwanted.hangup.mock.callCount(), 1);
    const request = listeners["telnyx.ready"]();
    await listeners["telnyx.ready"]();
    const guest = call("unique");
    phone.onCall(guest);
    assert.equal(guest.answer.mock.callCount(), 0);
    await request;
    assert.equal(guest.answer.mock.callCount(), 1);
    assert.equal(guest.options.localStream, stream);
    assert.deepEqual(requests, [
        ["/telnyx/website/session", "csrf_token=site"],
        ["/telnyx/website/invite", "csrf_token=site&ticket=ticket"],
    ]);
    guest.state = "active";
    phone.onCall(guest);
    await new Promise(setImmediate);
    assert.deepEqual(phases, ["microphone", "connecting", "connected", "waiting"]);
    phone.mute(true);
    phone.mute(false);
    assert.equal(guest.muteAudio.mock.callCount(), 1);
    assert.equal(guest.unmuteAudio.mock.callCount(), 1);
    phone.stop();
    phone.stop();
    assert.equal(guest.hangup.mock.callCount(), 1);
    assert.equal(client.disconnect.mock.callCount(), 1);
    assert.equal(track.stop.mock.callCount(), 1);
});

test("hangup before invite confirmation releases audio as soon as the nonce matches", async (t) => {
    const { phone, listeners, call, phases, track, client } = fixture(t);
    await phone.start(async () => {});
    const request = listeners["telnyx.ready"]();
    const guest = call("unique");
    phone.onCall(guest);
    guest.state = "hangup";
    guest.causeCode = 17;
    guest.options = {};
    phone.onCall(guest);
    await request;
    assert.equal(phases.at(-1), "busy");
    assert.equal(guest.answer.mock.callCount(), 0);
    assert.equal(track.stop.mock.callCount(), 1);
    assert.equal(client.disconnect.mock.callCount(), 1);
});

test("an early unrelated hangup cannot terminate the confirmed invitation", async (t) => {
    const { phone, listeners, call, track } = fixture(t);
    await phone.start(async () => {});
    const request = listeners["telnyx.ready"]();
    const other = call("wrong");
    phone.onCall(other);
    other.state = "destroy";
    phone.onCall(other);
    await request;
    const guest = call("unique");
    phone.onCall(guest);
    assert.equal(guest.answer.mock.callCount(), 1);
    assert.equal(track.stop.mock.callCount(), 0);
});

test("a destroyed unrelated call cannot block the correct call before HTTP confirmation", async (t) => {
    const { phone, listeners, call, track } = fixture(t);
    await phone.start(async () => {});
    const request = listeners["telnyx.ready"]();
    const other = call("wrong");
    phone.onCall(other);
    other.state = "destroy";
    other.options = {};
    phone.onCall(other);
    const guest = call("unique");
    phone.onCall(guest);
    assert.equal(guest.answer.mock.callCount(), 0);
    await request;
    assert.equal(other.answer.mock.callCount(), 0);
    assert.equal(guest.answer.mock.callCount(), 1);
    assert.equal(guest.hangup.mock.callCount(), 0);
    assert.equal(track.stop.mock.callCount(), 0);
});

test("unrelated and ambiguous inbound calls are never answered", async (t) => {
    const { phone, listeners, call } = fixture(t);
    await phone.start(async () => {});
    await listeners["telnyx.ready"]();
    const duplicate = call("unique");
    duplicate.options.customHeaders.push({ name: "x-connect-website", value: "unique" });
    for (const other of [call("wrong"), duplicate]) {
        phone.onCall(other);
        assert.equal(other.hangup.mock.callCount(), 1);
        assert.equal(other.answer.mock.callCount(), 0);
    }
    const right = call("unique");
    phone.onCall(right);
    assert.equal(right.answer.mock.callCount(), 1);
});

test("the voice menu can enter a queue before an employee answers", async (t) => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const { phone, phases, requests, progress } = fixture(t);
    phone.ticket = "ticket";
    progress.state = "active";
    await phone.checkState();
    for (const state of ["waiting", "answered"]) {
        progress.state = state;
        t.mock.timers.tick(2000);
        await new Promise(setImmediate);
    }
    t.mock.timers.tick(4000);
    assert.deepEqual(phases, ["active", "waiting", "active"]);
    assert.equal(requests.length, 3);
});

test("an overflow answer between polls supersedes the queue timeout at hangup", async (t) => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const { phone, phases, progress, track, listeners, call, requests } = fixture(t);
    await phone.start(async () => {});
    await listeners["telnyx.ready"]();
    const guest = call("unique");
    phone.onCall(guest);
    progress.state = "no-answer";
    guest.state = "active";
    phone.onCall(guest);
    await new Promise(setImmediate);
    assert.equal(phases.at(-1), "active");
    progress.state = "answered";
    guest.state = "hangup";
    phone.onCall(guest);
    assert.equal(track.stop.mock.callCount(), 1);
    t.mock.timers.tick(1000);
    await new Promise(setImmediate);
    assert.equal(requests.filter(([url]) => url.endsWith("/state")).length, 2);
    assert.equal(phases.at(-1), "ended");
});

for (const outcome of ["busy", "no-answer"]) {
    test(`a late ${outcome} result is shown after audio has stopped`, async (t) => {
        t.mock.timers.enable({ apis: ["setTimeout"] });
        const { phone, phases, progress, track, listeners, call } = fixture(t);
        await phone.start(async () => {});
        await listeners["telnyx.ready"]();
        const guest = call("unique");
        phone.onCall(guest);
        progress.state = "active";
        guest.state = "active";
        phone.onCall(guest);
        await new Promise(setImmediate);
        guest.state = "hangup";
        phone.onCall(guest);
        assert.equal(track.stop.mock.callCount(), 1);
        assert.equal(phases.at(-1), "ended");
        progress.state = outcome;
        t.mock.timers.tick(1000);
        await new Promise(setImmediate);
        assert.equal(phases.at(-1), outcome);
    });
}

test("staff PIN is only sent to Sales Desk and checked before microphone access", async (t) => {
    const { phone, phases, requests } = fixture(t);
    const microphone = t.mock.fn();
    navigator.mediaDevices.getUserMedia = microphone;
    globalThis.fetch = async (url, opts) => {
        requests.push([url, opts.body.toString()]);
        return { ok: true, json: async () => ({ error: "invalid_pin" }) };
    };
    await phone.start(() => assert.fail("unexpected SDK load"), "01234567");
    assert.deepEqual(requests, [["/telnyx/website/desk", "csrf_token=site&pin=01234567"]]);
    assert.deepEqual(phases, ["checking", "invalid_pin"]);
    assert.equal(microphone.mock.callCount(), 0);
});

test("staff invitation sends the ticket without the PIN", async (t) => {
    const { phone, listeners, requests } = fixture(t);
    const post = globalThis.fetch;
    globalThis.fetch = async (url, opts) => {
        if (url.endsWith("/desk")) {
            return { ok: true, json: async () => ({ ticket: "staff", token: "jwt" }) };
        }
        return post(url, opts);
    };
    await phone.start(async () => {}, "01234567");
    await listeners["telnyx.ready"]();
    assert.deepEqual(requests, [["/telnyx/website/invite", "csrf_token=site&ticket=staff"]]);
});

test("a repeated call after a page reload does not resume the ended session", async (t) => {
    const { phone, client } = fixture(t);
    client.connect = t.mock.fn(() => assert.equal(client.clearReconnectToken.mock.callCount(), 1));
    await phone.start(async () => {});
    assert.equal(client.connect.mock.callCount(), 1);
    assert.equal(phone.finished, undefined);
});

test("an unplugged headset keeps the call on another microphone", async (t) => {
    const { phone, phases, listeners, call } = fixture(t);
    await phone.start(async () => {});
    await listeners["telnyx.ready"]();
    const guest = call("unique");
    phone.onCall(guest);
    guest.state = "active";
    phone.onCall(guest);
    let readyState = "ended";
    guest.localStream = { getTracks: () => [], getAudioTracks: () => [{ readyState }] };
    guest.setAudioInDevice = t.mock.fn(async () => { readyState = "live"; });
    const spare = { stop: t.mock.fn(), getSettings: () => ({ deviceId: "built-in" }) };
    navigator.mediaDevices.getUserMedia = async () => ({ getTracks: () => [spare], getAudioTracks: () => [spare] });
    const lost = { callId: "guest", error: { code: 42002, fatal: true } };
    listeners["telnyx.error"](lost);
    await new Promise(setImmediate);
    assert.deepEqual(guest.setAudioInDevice.mock.calls[0].arguments, ["built-in"]);
    assert.equal(spare.stop.mock.callCount(), 1);
    assert.equal(phone.finished, undefined);
    readyState = "ended";
    navigator.mediaDevices.getUserMedia = async () => { throw new Error("none"); };
    listeners["telnyx.error"](lost);
    await new Promise(setImmediate);
    assert.equal(phases.at(-1), "failed");
});

test("a microphone prompt answered after the call keeps the outcome check", async (t) => {
    const { phone, listeners, call } = fixture(t);
    await phone.start(async () => {});
    await listeners["telnyx.ready"]();
    const guest = call("unique");
    phone.onCall(guest);
    guest.state = "active";
    phone.onCall(guest);
    const prompt = Promise.withResolvers();
    navigator.mediaDevices.getUserMedia = () => prompt.promise;
    listeners["telnyx.error"]({ callId: "guest", error: { code: 42002, fatal: true } });
    guest.state = "hangup";
    phone.onCall(guest);
    assert.equal(phone.finished, true);
    const stop = t.mock.method(phone, "stop");
    prompt.reject(new Error("dismissed"));
    await new Promise(setImmediate);
    assert.equal(stop.mock.callCount(), 0);
});

test("a call recovered by the SDK after a network change keeps its controls", async (t) => {
    const { phone, phases, listeners, track } = fixture(t);
    await phone.start(async () => {});
    await listeners["telnyx.ready"]();
    const sandbox = {
        performance, crypto, setTimeout, clearTimeout, setInterval, clearInterval,
        navigator: { userAgent: "test" }, document: { getElementById: () => null },
        HTMLMediaElement: class {}, console: { info() {}, debug() {}, log() {}, warn() {}, error() {} },
    };
    const sdk = new URL("../../connect_telnyx/static/src/lib/telnyx-webrtc.js", import.meta.url);
    runInNewContext(readFileSync(sdk, "utf8"), sandbox);
    const session = {
        calls: {}, options: { enableCallReports: false }, mediaConstraints: { audio: false, video: false },
        uuid: "local", trackCallReportUpload() {},
    };
    const options = {
        id: "guest", audio: false, video: false,
        onNotification: (event) => listeners["telnyx.notification"](event),
    };
    const original = new sandbox.TelnyxWebRTC.Call(session, options);
    original.direction = "inbound";
    phone.call = original;
    phone.connected = true;
    // Attach retires the old object and publishes a replacement with the same ID.
    await original.hangup({ isRecovering: true }, false);
    const recovered = new sandbox.TelnyxWebRTC.Call(session, { ...options, recoveredCallId: "guest", attach: true });
    assert.equal(phone.call, recovered);
    assert.equal(phone.finished, undefined);
    const mute = t.mock.method(recovered, "muteAudio", () => {});
    phone.mute(true);
    assert.equal(mute.mock.callCount(), 1);
    await recovered.hangup({ cause: "NORMAL_CLEARING", causeCode: 16 }, false);
    assert.equal(phases.at(-1), "ended");
    assert.equal(track.stop.mock.callCount(), 1);
});
