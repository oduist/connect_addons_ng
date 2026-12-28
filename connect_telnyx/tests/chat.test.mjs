import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {runInNewContext} from 'node:vm'
import {chatRequest, forgetConversation, mayReply, sameRoute, selectConversation} from '../static/src/components/chat/session.js'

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

test('My Chats sends only a local record ID and cannot route to a provider profile', () => {
    assert.deepEqual(chatRequest(null, 'list_assistant_chats', []),
        ['connect.telnyx.ai.chat', 'list_assistant_chats', []])
    assert.deepEqual(chatRequest(null, 'reply_assistant_chat', [7, 'revision', 'Hello']),
        ['connect.telnyx.ai.chat', 'reply_assistant_chat', [[7], 'revision', 'Hello']])
    for (const id of ['carrier-thread', '7', 0, -1, null]) {
        assert.throws(() => chatRequest(null, 'read_assistant_chat', [id]))
    }
    assert.deepEqual(chatRequest(13, 'read_assistant_chat', ['carrier-thread']),
        ['connect.telnyx.ai.messaging', 'read_assistant_chat', [[13], 'carrier-thread']])
})

test('revoking an open assignment clears the transcript, draft and stale status', () => {
    const state = fixture()
    state.chat.messages = [{text: 'Service request'}]
    state.notice = 'Reply submitted'
    state.rows.push({...selected, id: 'two'})
    forgetConversation(state, 'two')
    assert.equal(state.draft, 'Friday works')
    assert.equal(state.chat.messages.length, 1)
    forgetConversation(state, 'one')
    assert.deepEqual(state.rows, [])
    assert.equal(state.chat, null)
    assert.equal(state.draft, '')
    assert.equal(state.notice, '')
    assert.ok(!mayReply(state))
})

for (const removed of [1, 2]) {
    test('revocation during My Chats refresh drops only the revoked draft, removed = ' + removed, async () => {
        const source = readFileSync(new URL('../static/src/components/chat/chats.js', import.meta.url), 'utf8')
        let revoke
        const bus = {subscribe: (_, callback) => { revoke = callback }}
        const AssistantChats = runInNewContext(source.replace(/^import .*$/gm, '').replace('export class', 'class') +
            '\nAssistantChats', {
            Component: class {}, Layout: {}, registry: {category: () => ({add() {}})},
            subscribe: (bus, ...args) => bus.subscribe(...args), useService: () => bus, useState: state => state, useRef() {}, useSubEnv() {}, getDefaultConfig: () => ({}), useEffect() {}, document: {},
            onMounted() {}, onWillDestroy() {}, useExternalListener() {}, _t: text => text,
            chatRequest, forgetConversation, mayReply, sameRoute, selectConversation,
        })
        const view = new AssistantChats()
        view.env = {config: {}}
        view.props = {action: {}}
        view.setup()
        const chat = {...selected, id: 1}
        const rows = [chat, {...selected, id: 2}]
        Object.assign(view.state, fixture(), {chat, rows})
        let lists = 0
        view.orm = {call: async (_, method) => method === 'list_assistant_chats' ?
            (++lists === 1 ? rows : rows.filter(row => row.id !== removed)) : {...chat, revision: 'new'}}
        const loading = view.refresh()
        revoke({id: removed, removed: true})
        await loading
        await new Promise(resolve => setImmediate(resolve))
        assert.equal(view.state.rows.some(row => row.id === removed), false)
        assert.equal(view.state.chat?.revision, removed === 1 ? undefined : 'new')
        assert.equal(view.state.draft, removed === 1 ? '' : 'Friday works')
        assert.equal(view.ready, removed !== 1)
    })
}

test('a reloaded assistant chat page keeps its profile and restores the operator filter', async () => {
    const source = readFileSync(new URL('../static/src/components/chat/chats.js', import.meta.url), 'utf8')
    let mounted
    const AssistantChats = runInNewContext(source.replace(/^import .*$/gm, '').replace('export class', 'class') +
        '\nAssistantChats', {
        Component: class {}, Layout: {}, registry: {category: () => ({add() {}})},
        useService: () => ({}), useState: state => state, useRef() {}, useSubEnv() {}, getDefaultConfig: () => ({}), useEffect() {}, document: {},
        onMounted: callback => { mounted = callback }, onWillDestroy() {}, useExternalListener() {}, _t: text => text,
        chatRequest, forgetConversation, mayReply, sameRoute, selectConversation,
    })
    const domain = [['share', '=', false]]
    const open = async params => {
        const view = new AssistantChats(), calls = [], saved = {}
        view.env = {config: {}}
        view.props = {action: {params}}
        view.setup()
        view.router = {pushState: state => Object.assign(saved, state)}
        view.orm = {call: async (model, method, args) => {
            calls.push([model, method, args[0]?.[0]])
            return method === 'action_open_chats' ? {params: {name: 'Service', operatorDomain: domain}} : []
        }}
        mounted()
        await new Promise(resolve => setImmediate(resolve))
        return {view, calls, saved}
    }
    const first = await open({profile: 13, name: 'Service', operatorDomain: domain})
    assert.deepEqual(first.calls, [['connect.telnyx.ai.messaging', 'list_assistant_chats', 13]])
    const again = await open({action: 'connect_telnyx.live_chats', ...first.saved})
    assert.deepEqual(again.calls, [['connect.telnyx.ai.messaging', 'action_open_chats', 13],
        ['connect.telnyx.ai.messaging', 'list_assistant_chats', 13]])
    assert.equal(again.view.name, 'Service')
    assert.equal(AssistantChats.displayName, 'Assistant chats')
    assert.equal(again.view.operatorDomain, domain)
})

test('the chats page brings the control panel that Odoo 16 gives to views only', () => {
    const source = readFileSync(new URL('../static/src/components/chat/chats.js', import.meta.url), 'utf8')
    assert.match(source, /useSubEnv\(\{config: \{\.\.\.getDefaultConfig\(\), \.\.\.this\.env\.config\}\}\)/)
})
