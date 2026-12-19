import test from 'node:test'
import assert from 'node:assert/strict'
import {mayReply, selectConversation} from '../static/src/components/chat/session.js'

const selected = {
    id: 'one', channel: 'WhatsApp', sender: '+12025550060',
    customer: '+12025550073', mode: 'mine', revision: 'first',
}

function fixture() {
    return {rows: [{...selected}], chat: {...selected}, draft: 'Friday works'}
}

test('reloading a thread keeps the draft for the current operator and updates the list', () => {
    const state = fixture()
    selectConversation(state, {...selected, revision: 'second'})
    assert.equal(state.draft, 'Friday works')
    assert.equal(state.rows[0].revision, 'second')
    assert.ok(mayReply(state))
})

test('changing any endpoint, thread or operator drops the draft', () => {
    for (const change of [{customer: '+12025550077'}, {sender: '+12025550061'}, {channel: 'RCS'},
                          {id: 'two'}, {mode: 'ai'}, {mode: 'other'}, null]) {
        const state = fixture()
        selectConversation(state, change && {...selected, ...change})
        assert.equal(state.draft, '')
        assert.ok(!mayReply(state))
    }
})

test('an uncertain, pending, oversized, unowned or empty draft cannot be sent', () => {
    for (const change of [{pending: true}, {stale: true}, {draft: ' '}, {draft: 'x'.repeat(1501)},
                          {chat: {...selected, mode: 'other'}}, {chat: null}, {chat: {...selected, revision: ''}}]) {
        assert.ok(!mayReply({...fixture(), ...change}))
    }
})

test('a receipt in another tab blocks a duplicate draft until the next turn', () => {
    for (const receipt of ['sent', 'check']) {
        const state = fixture()
        selectConversation(state, {...selected, receipt})
        assert.equal(state.draft, '')
        state.draft = 'Retry?'
        assert.ok(!mayReply(state))
    }
})
