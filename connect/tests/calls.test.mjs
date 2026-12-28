import test from "node:test"
import assert from "node:assert/strict"
import {callPeer} from "../static/src/components/calls/call_peer.js"

const ME = 7
const call = values => ({caller: "101", called: "+15550100", caller_user: false, called_users: [], partner: false, ...values})

test("a received call shows the caller", () => {
    const peer = callPeer(call({caller_user: [8, "Ann"], called: "102", called_users: [ME, "Me"]}), ME)
    assert.equal(peer.received, true)
    assert.equal(peer.number, "101")
    assert.equal(peer.name, "Ann")
    assert.match(peer.avatar, /res\.users.*id=8$/)
})
test("dialing a group I belong to stays an outgoing call", () => {
    const peer = callPeer(call({caller_user: [ME, "Me"], called: "600", called_users: [ME, "Me"]}), ME)
    assert.equal(peer.received, false)
    assert.equal(peer.number, "600")
    assert.equal(peer.user, false)
    assert.equal(peer.name, "")
})
test("an external call without a contact has no name and keeps the default picture", () => {
    const peer = callPeer(call({caller_user: [ME, "Me"]}), ME)
    assert.equal(peer.number, "+15550100")
    assert.equal(peer.name, "")
    assert.match(peer.avatar, /default_contact\.jpg$/)
})
test("a contact is named without its company and a colleague keeps the full name", () => {
    assert.equal(callPeer(call({partner: [3, "Acme, John Smith"], partner_name: "John Smith"}), ME).name, "John Smith")
    assert.equal(callPeer(call({partner: [4, "Acme, Inc."], partner_name: "Acme, Inc."}), ME).name, "Acme, Inc.")
    assert.equal(callPeer(call({called_users: [8, "Smith, Ann"]}), ME).name, "Smith, Ann")
})
