import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from "node:fs"
import {runInNewContext} from "node:vm"
import {answerWithApproval, checkSupervision, coachReference, forgetSupervision, isCoachInvite, respondToSupervision} from '../static/src/components/phone/phone/supervision.js'
import {TelnyxLine} from '../static/src/components/phone/phone/lines.js'

function setup() {
    const calls = []
    const notice = {id: 42, mode: 'whisper', state: 'asking'}
    const line = {sid: 'v3:phone', headers: new Map(), incoming: true, accepted: true}
    const phone = {
        session: line, state: {}, _disconnect(leg) { leg.ended = true },
        orm: {async call(model, method, args) {
            calls.push([model, method, args])
            return method === 'supervision_notice' ? notice : false
        }},
    }
    return {calls, phone, notice, line}
}

function ringing(...references) {
    const {phone} = setup()
    const counts = {answers: 0, checks: 0, warnings: 0}
    const customHeaders = references.map(value => ({name: 'X-Connect-Coach', value}))
    const line = new TelnyxLine({direction: 'inbound', options: {customHeaders}}, {})
    phone.session = line
    phone.supervisorAnswerUnavailable = () => ++counts.warnings
    phone.notice = {id: 42, mode: 'whisper', state: 'joining'}
    phone.orm.call = async (_, method) => {
        assert.equal(method, 'supervisor_line')
        counts.checks++
        return phone.notice
    }
    const take = () => answerWithApproval(phone, line, () => ++counts.answers)
    return {phone, line, take, counts}
}

test('revocation after ringing is checked before a supervisor can answer', async () => {
    const {phone, line, take, counts} = ringing('a'.repeat(32))
    await checkSupervision(phone, line)
    assert.equal(line.assistance.host, true)
    phone.notice = false
    await take()
    assert.equal(line.ended, true)
    assert.deepEqual(counts, {checks: 2, answers: 0, warnings: 0})
})

test('a late approval, connection error or lost request cannot open audio', async () => {
    for (const outcome of ['ended', 'missing', 'offline', 'changed', 'stop', 'pending']) {
        const {phone, line, take, counts} = ringing('b'.repeat(32))
        if (outcome !== 'missing') await checkSupervision(phone, line)
        let settle
        phone.notice = new Promise((resolve, reject) => {
            settle = () => {
                if (outcome === 'ended') line.ended = true
                if (outcome === 'offline') return reject(Error('no connection'))
                if (outcome === 'missing') return resolve(false)
                resolve({id: 42, mode: outcome === 'changed' ? 'barge' : 'whisper',
                    state: outcome === 'stop' ? 'ending' : outcome === 'pending' ? 'asking' : 'joining'})
            }
        })
        const pending = take()
        settle()
        await pending
        assert.equal(counts.answers, 0, outcome)
        assert.equal(Boolean(line.ended), outcome === 'ended', outcome)
        if (outcome !== 'ended') assert.equal(counts.warnings, 1, outcome)
        clearTimeout(line.noticeTimer)
    }
})

test('one current approval can answer a waiting line once even on double click', async () => {
    const {phone, line, take, counts} = ringing('C'.repeat(32))
    phone.session = {accepted: true, held: true}
    await Promise.all([take(), take()])
    assert.deepEqual(counts, {answers: 1, checks: 1, warnings: 0})
    assert.equal(phone.session.held, true)
    assert.equal(phone.state.assistance, undefined)
    clearTimeout(line.noticeTimer)
})

test('ambiguous and malformed supervision headers never fall back to ordinary pickup', async () => {
    const ref = 'd'.repeat(32)
    for (const hints of [[ref, ref], ['short'], [null], ['']]) {
        const {line, take, counts} = ringing(...hints)
        assert.equal(isCoachInvite(line), true)
        assert.equal(coachReference(line), null)
        await take()
        assert.deepEqual(counts, {answers: 0, checks: 0, warnings: 1})
        assert.equal(line.ended, false)
    }
    const {take, counts} = ringing()
    const ordinary = take()
    assert.deepEqual(counts, {answers: 1, checks: 0, warnings: 0})
    await ordinary
})

test('only an explicit decision on the active phone can accept the named mode', async () => {
    const {calls, phone, notice, line} = setup()
    await checkSupervision(phone, line)
    assert.equal(phone.state.assistance.id, 42)
    assert.equal(calls.length, 1)
    line.held = true
    await respondToSupervision(phone, 'allow')
    line.held = false
    assert.equal(calls.length, 1)
    const result = respondToSupervision(phone, 'allow')
    await respondToSupervision(phone, 'allow')
    notice.state = 'joining'
    await result
    assert.deepEqual(calls[1], ['connect.telnyx.supervision', 'answer_supervision', [42, 'v3:phone', 'whisper', true]])
    assert.equal(calls.filter(c => c[1] === 'answer_supervision').length, 1)
    forgetSupervision(phone, line)
    assert.deepEqual(calls.at(-1), ['connect.telnyx.supervision', 'stop_supervision', [42]])
})

test('the SIP hint alone cannot make the phone disconnect or authorize audio', async () => {
    const {calls, phone, line} = setup()
    line.headers.set('Connect-Coach', 'fake')
    assert.equal(coachReference(line), null)
    line.headers.set('Connect-Coach', 'a'.repeat(32))
    await checkSupervision(phone, line)
    assert.equal(calls[0][1], 'supervisor_line')
    assert.equal(line.ended, undefined)
    phone.orm.call = async () => ({state: 'active', id: 8, mode: 'monitor'})
    await checkSupervision(phone, line)
    assert.equal(phone.state.assistance.host, true)
    phone.orm.call = async () => false
    await checkSupervision(phone, line)
    assert.equal(line.ended, true)
})

test('delayed notifications cannot leak to a different or completed browser line', async () => {
    const {phone, line} = setup()
    const result = checkSupervision(phone, line)
    phone.session = {sid: 'another'}
    await result
    assert.equal(phone.state.assistance, undefined)
    const second = checkSupervision(phone, line)
    forgetSupervision(phone, line)
    line.ended = true
    await second
    assert.equal(line.assistance, null)
})

test('a failed decision is not submitted again when checking the current state', async () => {
    const {calls, phone, line} = setup()
    await checkSupervision(phone, line)
    phone.orm.call = async (_, method) => {
        calls.push([method])
        throw Error('unconfirmed')
    }
    let warnings = 0
    phone.supervisionUnconfirmed = () => ++warnings
    await respondToSupervision(phone, 'decline')
    assert.equal(warnings, 1)
    assert.equal(phone.state.assistance.stale, true)
    assert.equal(calls.filter(c => c[0] === 'answer_supervision').length, 1)
    line.ended = true
    forgetSupervision(phone, line)
})

test("a background refresh keeps the reason a supervision request failed", async () => {
    const source = readFileSync(new URL("../static/src/components/queues/supervision.js", import.meta.url), "utf8")
    const Board = runInNewContext(source.replace(/^import .*$/gm, "").replace("export class", "class") + "\nSupervision",
        {owl: {Component: class {}, hooks: {}, tags: {xml: () => ""}}, _t: text => text, registry: {category: () => ({add() {}})}})
    let denied = true
    let offline = false
    const page = Object.assign(Object.create(Board.prototype), {
        state: {board: {}, busy: false, error: "", notice: ""},
        orm: {async call(_, method) {
            if (method === "supervision_board" && offline) throw new Error("offline")
            if (method === "request_supervision" && denied) throw {data: {message: "The call ended."}}
            return {employees: []}
        }},
    })
    await page.run("request_supervision", "key", "monitor")
    await page.run(null)
    assert.equal(page.state.error, "The call ended.")
    assert.ok(page.state.board)
    offline = true
    await page.run(null)
    assert.equal(page.state.error, "The call ended.")
    assert.equal(page.state.board, null)
    offline = false
    await page.run(null)
    assert.equal(page.state.error, "The call ended.")
    await page.run()
    assert.equal(page.state.error, "")
    denied = false
    await page.run("request_supervision", "key", "monitor")
    assert.equal(page.state.error, "")
})
