import test from 'node:test'
import assert from 'node:assert/strict'
import {guestNumber, runRoomCommand, watchRoom, forgetRoom} from '../static/src/components/phone/phone/hosted.js'

function setup() {
    const room = {payload: {channel_sid: 'operator', code: 'one-use'}, deadline: Date.now() + 20000, stage: 'waiting'}
    const line = {room, accepted: true}
    let calls = []
    const phone = {session: line, state: {}, orm: {async call(...args) {
        calls.push(args)
        return 'connected'
    }}}
    return {room, line, phone, calls}
}

test('only international telephone numbers may be invited', () => {
    assert.equal(guestNumber('+1 (202) 555-0145'), '+12025550145')
    for (const value of ['3141', '+0 415 555 0145', '+1202#', '+12025550145;ext=4', '+1234567890123456', true]) {
        assert.equal(guestNumber(value), null)
    }
})

test('the host tab sends only the bound room handle and the chosen action', async () => {
    const {room, line, phone, calls} = setup()
    await watchRoom(phone, line)
    assert.equal(phone.state.roomStage, 'connected')
    await runRoomCommand(phone, line, room, 'mute', 'caller', true)
    assert.deepEqual(calls, [
        ['connect.channel', 'telnyx_consultation_status', [room.payload]],
        ['connect.channel', 'telnyx_conference_mute', [room.payload, 'caller', true]],
    ])
    assert.equal(await runRoomCommand(phone, line, room, 'transfer'), null)
    line.held = true
    assert.equal(await runRoomCommand(phone, line, room, 'invite', '+12025550145'), null)
    assert.equal(calls.length, 2)
})

test('a late response cannot expose the roster after hangup or a line switch', async () => {
    for (const invalidate of [(phone, line) => forgetRoom(line), phone => { phone.session = {} },
        (phone, line) => { line.ended = true }, (phone, line) => { line.held = true }]) {
        const {room, line, phone} = setup()
        const response = runRoomCommand(phone, line, room, 'participants')
        invalidate(phone, line)
        assert.equal(await response, null)
    }
    const {room, line, phone} = setup()
    let closed = 0
    room.close = () => ++closed
    const stage = watchRoom(phone, line)
    forgetRoom(line)
    await stage
    assert.equal(phone.state.roomStage, undefined)
    assert.equal(closed, 1)
})

test('status timeout offers a manual check and never redials', async () => {
    const {room, line, phone} = setup()
    room.deadline = 0
    phone.orm.call = async () => { throw Error('timeout') }
    await watchRoom(phone, line)
    assert.equal(room.stage, 'uncertain')
    assert.equal(room.timer, undefined)
})
