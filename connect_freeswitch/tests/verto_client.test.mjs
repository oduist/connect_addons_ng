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
