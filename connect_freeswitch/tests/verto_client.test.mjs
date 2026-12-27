/** Run locally with node --test connect_freeswitch/tests/verto_client.test.mjs. */
import assert from "node:assert/strict";
import test from "node:test";
import { VertoClient } from "../static/src/js/verto_client.js";

function phone() {
    const client = new VertoClient({});
    client.state = "registered";
    client.sent = [];
    client._sendRpc = async (method, params) => client.sent.push({ method, params });
    return client;
}

test("cancel while microphone permission is pending releases the late stream", async () => {
    const client = phone();
    let grant;
    let stopped = false;
    client._getMediaStream = () => new Promise(resolve => { grant = resolve; });
    const calling = client.call("123");
    await client.hangup();
    grant({ getTracks: () => [{ stop() { stopped = true; } }] });
    await calling;
    assert.equal(client.callState, "idle");
    assert.equal(stopped, true);
    assert.deepEqual(client.sent, []);
});

test("decline sends the rejection cause alongside dialogParams only before answer", async () => {
    for (const state of ["incoming", "active"]) {
        const client = phone();
        client.currentCall = { callId: "in" };
        client._setCallState(state);
        await client.hangup();
        const { method, params } = client.sent[0];
        assert.equal(method, "verto.bye");
        assert.deepEqual(params.dialogParams, { callID: "in" });
        assert.equal(params.cause, state === "incoming" ? "CALL_REJECTED" : undefined);
    }
});

test("declining a second call and receiving its BYE preserves the active call", async () => {
    const client = phone();
    client.currentCall = { callId: "first" };
    client._setCallState("active");
    await client._handleInvite({ callID: "second" });
    assert.equal(client.sent[0].method, "verto.bye");
    assert.equal(client.sent[0].params.dialogParams.callID, "second");
    assert.equal(client.sent[0].params.cause, "USER_BUSY");
    client._handleEvent({ method: "verto.bye", params: { callID: "second" } });
    assert.equal(client.getCallId(), "first");
    assert.equal(client.callState, "active");
});

test("failed auto-answer leaves no phantom incoming dialog", async () => {
    const client = phone();
    client._getMediaStream = async () => { throw new Error("Permission denied"); };
    await client._handleInvite({ callID: "in", verto_h_auto_answer: "true" });
    assert.equal(client.callState, "idle");
    assert.equal(client.getCallId(), "");
    assert.equal(client.sent[0].method, "verto.bye");
});

test("an SDP-free final answer completes early media", async () => {
    const client = phone();
    client.currentCall = { callId: "out" };
    const descriptions = [];
    client.peerConnection = {
        signalingState: "have-local-offer",
        async setRemoteDescription(description) {
            descriptions.push(description);
            this.remoteDescription = description;
        },
    };
    client._handleMedia({ sdp: "early" });
    await client._handleAnswer({});
    assert.deepEqual(descriptions, [
        { type: "pranswer", sdp: "early" },
        { type: "answer", sdp: "early" },
    ]);
    assert.equal(client.callState, "active");
});

test("early media works in a browser without provisional answers", async () => {
    const client = phone();
    client.currentCall = { callId: "out" };
    const descriptions = [];
    client.peerConnection = {
        signalingState: "have-local-offer",
        async setRemoteDescription(description) {
            if (description.type === "pranswer") {
                throw Object.assign(new Error("not implemented"), { name: "NotSupportedError" });
            }
            descriptions.push(description);
            this.signalingState = "stable";
        },
    };
    client._handleMedia({ sdp: "early" });
    await client._handleAnswer({});
    assert.deepEqual(descriptions, [{ type: "answer", sdp: "early" }]);
    assert.equal(client.callState, "active");
    assert.deepEqual(client.sent, []);
});

test("a previous call's mute state does not carry into a new stream", async () => {
    const client = phone();
    const track = { enabled: true };
    client.localStream = { getTracks: () => [], getAudioTracks: () => [track] };
    client.currentCall = { callId: "first" };
    assert.equal(client.toggleMute(), true);
    await client.hangup();
    assert.equal(client.isMuted(), false);
    assert.equal(client.currentCall, null);
});

test("ICE gathering does not complete on the first host candidate", async () => {
    const client = phone();
    const pc = { iceGatheringState: "gathering" };
    let completed = false;
    const gathering = client._waitForIceGathering(pc).then(() => { completed = true; });
    pc.onicecandidate?.({ candidate: { type: "host" } });
    await Promise.resolve();
    assert.equal(completed, false);
    pc.iceGatheringState = "complete";
    pc.onicegatheringstatechange();
    await gathering;
    assert.equal(completed, true);
});

test("a reconnect answers the server's attach offer and keeps the call", async () => {
    const client = phone();
    client._login = async () => {};
    client._startHeartbeat = () => {};
    client.currentCall = { callId: "live" };
    client._setCallState("active");
    client._prepareMedia = async () => (client.peerConnection = {
        iceGatheringState: "complete",
        localDescription: { sdp: "local" },
        close() {},
        async createAnswer() {},
        async setLocalDescription() {},
        async setRemoteDescription() {},
    });
    await client._startSession();
    await client._handleAttach({ callID: "live", sdp: "offer" });
    client._handleEvent({ method: "verto.clientReady", params: { reattached_sessions: ["live"] } });
    assert.deepEqual(client.sent.map(({ method }) => method), ["verto.attach"]);
    assert.equal(client.sent[0].params.sdp, "local");
    assert.equal(client.callState, "active");
});

test("a second connection loss during recovery keeps the call", async () => {
    globalThis.WebSocket ??= { OPEN: 1 };
    for (const open of [false, true]) {
        const client = phone();
        client.ws = { readyState: open ? WebSocket.OPEN : 3 };
        client.currentCall = { callId: "live" };
        client._setCallState("active");
        client._answerOffer = async () => { throw new Error("Connection closed"); };
        await client._handleAttach({ callID: "live", sdp: "offer" });
        assert.equal(client.getCallId(), open ? "" : "live");
        assert.equal(client.callState, open ? "idle" : "active");
    }
});

test("slow timers of a hidden tab do not drop a healthy connection", (t) => {
    t.mock.timers.enable({ apis: ["setInterval", "Date"] });
    for (const answered of [true, false]) {
        const client = phone();
        // Browsers fire the timers of a hidden tab once a minute.
        client.heartbeatInterval = 60000;
        let closed = 0;
        client.ws = { close() { closed++; client._stopHeartbeat(); } };
        client._startHeartbeat();
        client.heartbeatInterval = 25000;
        for (let tick = 0; tick < 3; tick++) {
            t.mock.timers.tick(60000);
            if (answered) client._handleMessage({ id: -1, result: {} });
        }
        client._stopHeartbeat();
        assert.equal(closed, answered ? 0 : 1);
    }
});

test("muting while a recovered call reopens the microphone is kept", async () => {
    const client = phone();
    const stream = () => {
        const track = { enabled: true, stop() {} };
        return { getTracks: () => [track], getAudioTracks: () => [track] };
    };
    client.localStream = stream();
    client.currentCall = { callId: "live" };
    client._setCallState("active");
    client._createPeerConnection = () => ({
        iceGatheringState: "complete",
        localDescription: { sdp: "local" },
        addTrack() {},
        async createAnswer() {},
        async setLocalDescription() {},
        async setRemoteDescription() {},
    });
    let open;
    client._getMediaStream = () => new Promise(resolve => { open = resolve; });
    const attaching = client._handleAttach({ callID: "live", sdp: "offer" });
    assert.equal(client.toggleMute(), true);
    const reopened = stream();
    open(reopened);
    await attaching;
    assert.equal(client.localStream, reopened);
    assert.equal(client.isMuted(), true);
});

test("a newer recovery replaces one still opening the microphone", async () => {
    globalThis.WebSocket ??= { OPEN: 1 };
    for (const fails of [false, true]) {
        const client = phone();
        client.ws = { readyState: WebSocket.OPEN };
        client.currentCall = { callId: "live" };
        client._setCallState("active");
        client._createPeerConnection = () => ({
            iceGatheringState: "complete",
            localDescription: { sdp: "local" },
            addTrack() {},
            async createAnswer() {},
            async setLocalDescription() {},
            async setRemoteDescription() {},
        });
        const microphones = [];
        client._getMediaStream = () => new Promise((resolve, reject) => {
            microphones.push({ resolve, reject });
        });
        const stream = () => {
            const track = { enabled: true, stopped: false, stop() { this.stopped = true; } };
            return { track, getTracks: () => [track], getAudioTracks: () => [track] };
        };
        const first = client._handleAttach({ callID: "live", sdp: "first" });
        const second = client._handleAttach({ callID: "live", sdp: "second" });
        const [stale, current] = [stream(), stream()];
        if (fails) microphones[0].reject(new Error("Microphone access failed"));
        else microphones[0].resolve(stale);
        await first;
        microphones[1].resolve(current);
        await second;
        assert.equal(stale.track.stopped, !fails);
        assert.equal(client.localStream, current);
        assert.equal(client.callState, "active");
        assert.deepEqual(client.sent.map(({ method }) => method), ["verto.attach"]);
    }
});

test("answering is reported before the media is ready", async () => {
    const client = phone();
    const seen = [];
    client.onCallStateChange = state => seen.push([state, Boolean(client.currentCall?.answering)]);
    client._answerOffer = async () => {};
    await client._handleInvite({ callID: "in" });
    await client.answer();
    assert.deepEqual(seen, [["incoming", false], ["incoming", true]]);
});

test("a call that ended while offline is cleared, a newer call is kept", async () => {
    for (const replaced of [false, true]) {
        const client = phone();
        client._login = async () => {};
        client._startHeartbeat = () => {};
        client.currentCall = { callId: "old" };
        await client._startSession();
        if (replaced) client.currentCall = { callId: "new" };
        client._handleEvent({ method: "verto.clientReady", params: { reattached_sessions: [] } });
        assert.equal(client.getCallId(), replaced ? "new" : "");
    }
});

test("an unknown reattached call is ended", async () => {
    const client = phone();
    client._handleEvent({ method: "verto.attach", params: { callID: "orphan", sdp: "offer" } });
    assert.equal(client.sent[0].method, "verto.bye");
    assert.equal(client.sent[0].params.dialogParams.callID, "orphan");
});

test("each tab owns its session ID and a reload keeps it", () => {
    const values = new Map();
    const listeners = [];
    const saved = Object.getOwnPropertyDescriptor(globalThis, "sessionStorage");
    Object.defineProperty(globalThis, "sessionStorage", { configurable: true, value: {
        getItem: key => values.get(key) ?? null,
        setItem: (key, value) => values.set(key, value),
        removeItem: key => values.delete(key),
    } });
    globalThis.addEventListener = (type, listener) => listeners.push(listener);
    try {
        const first = new VertoClient({}).sessionId;
        assert.notEqual(new VertoClient({}).sessionId, first);
        listeners[0]();
        assert.equal(new VertoClient({}).sessionId, first);
    } finally {
        delete globalThis.addEventListener;
        delete globalThis.sessionStorage;
        if (saved) Object.defineProperty(globalThis, "sessionStorage", saved);
    }
});

test("a rejected login is retried when fresh credentials arrive", async () => {
    globalThis.WebSocket ??= { OPEN: 1 };
    const client = new VertoClient({ login: "agent7", password: "old" });
    client.ws = { readyState: WebSocket.OPEN };
    client._startHeartbeat = () => {};
    const passwords = [];
    client._sendRpc = async (method, { passwd }) => {
        passwords.push(passwd);
        if (passwd === "old") throw new Error("rejected");
    };
    await assert.rejects(client._startSession());
    assert.equal(client.state, "error");
    client.updateCredentials({ login: "agent7", password: "new" });
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(passwords, ["old", "new"]);
    assert.equal(client.state, "registered");
});

test("a tone sent without a connection does not raise an unhandled rejection", async () => {
    const client = new VertoClient({});
    client.currentCall = { callId: "live" };
    client._setCallState("active");
    client.sendDTMF("1");
    await new Promise(resolve => setImmediate(resolve));
});

test("an auto-answered call reports its caller", () => {
    const seen = [];
    const client = new VertoClient({ onCallStateChange: (state, data) => seen.push(data) });
    client.currentCall = { callId: "in", callerName: "Ann", callerNumber: "101" };
    client._setCallState("active");
    assert.deepEqual(seen, [{ callerName: "Ann", callerNumber: "101" }]);
});

test("a hidden tab leaves an auto-answered call to the visible tab", async () => {
    globalThis.document = { hidden: true };
    try {
        for (const takenElsewhere of [true, false]) {
            const client = phone();
            client.hiddenAnswerDelay = 5;
            let answers = 0;
            client.answer = async () => { answers++; };
            const invite = client._handleInvite({ callID: "in", verto_h_auto_answer: "true" });
            assert.equal(answers, 0);
            if (takenElsewhere) client._handleEvent({ method: "verto.bye", params: { callID: "in" } });
            await invite;
            assert.equal(answers, takenElsewhere ? 0 : 1);
        }
    } finally {
        delete globalThis.document;
    }
});

test("reconnecting continues after a long outage", () => {
    const client = phone();
    client.reconnectAttempt = 500;
    client._scheduleReconnect();
    assert.equal(client.state, "reconnecting");
    assert.ok(client.reconnectTimer);
    client._clearReconnectTimer();
});

test("a rejected login is retried with refreshed credentials", async () => {
    globalThis.WebSocket ??= { OPEN: 1 };
    for (const unavailable of [false, true]) {
        const client = new VertoClient({
            login: "agent7",
            password: "old",
            refreshCredentials: async () => {
                if (unavailable) throw new Error("Odoo is restarting");
                return { login: "agent7", password: "new" };
            },
        });
        client.ws = { readyState: WebSocket.OPEN };
        client.maxReconnectDelay = 1;
        client._startHeartbeat = () => {};
        const passwords = [];
        client._sendRpc = async (method, { passwd }) => {
            passwords.push(passwd);
            if (passwords.length === 1) throw new Error("rejected");
        };
        await assert.rejects(client._startSession());
        await new Promise(resolve => setTimeout(resolve, 20));
        assert.deepEqual(passwords, ["old", unavailable ? "old" : "new"]);
        assert.equal(client.state, "registered");
        assert.equal(client.loginRetryTimer, null);
    }
});

test("a login without an answer closes the socket to reconnect", async () => {
    globalThis.WebSocket ??= { OPEN: 1 };
    const client = new VertoClient({ login: "agent7", password: "secret" });
    let closed = 0;
    client.ws = { readyState: WebSocket.OPEN, close() { closed++; } };
    client._sendRpc = async () => {
        throw Object.assign(new Error("Request timeout"), { timeout: true });
    };
    await assert.rejects(client._startSession());
    assert.equal(closed, 1);
    assert.equal(client.loginRetryTimer, null);
});

test("a lost connection stops an incoming call but keeps an active one", async () => {
    const saved = globalThis.WebSocket;
    globalThis.WebSocket = class { static OPEN = 1; };
    try {
        for (const state of ["incoming", "active"]) {
            const client = new VertoClient({});
            const connecting = assert.rejects(client.connect());
            client.currentCall = { callId: "live" };
            client._setCallState(state);
            client.ws.onclose({ code: 1006 });
            client._clearReconnectTimer();
            await connecting;
            assert.equal(client.callState, state === "active" ? "active" : "idle");
        }
    } finally {
        globalThis.WebSocket = saved;
    }
});

test("dialing does not replace a call that is being auto-answered", async () => {
    const client = phone();
    client.currentCall = { callId: "in", answering: true };
    await assert.rejects(client.call("123"));
    assert.equal(client.getCallId(), "in");
});

test("TURN servers without credentials do not break the ICE configuration", () => {
    const stun = { urls: "stun:stun.example.com" };
    const relay = { urls: "turn:turn.example.com", username: "u", credential: "c" };
    const client = new VertoClient({ iceServers: [stun, { urls: "turn:turn.example.com" }, relay] });
    assert.deepEqual(client.iceServers, [stun, relay]);
});
