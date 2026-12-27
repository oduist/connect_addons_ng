import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {runInNewContext} from 'node:vm'

const source = name => readFileSync(new URL('../static/src/' + name, import.meta.url), 'utf8')
    .replace(/^import .*$/gm, '').replace(/^export /gm, '')

test('refresh follows a changed deadline without dropping notes or resubmitting the old date', async () => {
    const Agenda = runInNewContext(source('components/agenda/agenda.js') + '\nCallAgenda', {
        owl: {Component: class {}, hooks: {}, tags: {xml: () => ""}}, Dialog: class {}, registry: {category: () => ({add() {}})},
    })
    const agenda = Object.create(Agenda.prototype)
    const row = {id: 7, date: '2026-01-10'}
    agenda.state = {drafts: {}, rows: [row]}
    agenda.select(row)
    agenda.draft.result = 'Call back'
    agenda.state.rows = [{...row, date: '2026-01-15'}]
    agenda.select(agenda.current)
    assert.equal(agenda.draft.date, '2026-01-15')
    assert.equal(agenda.draft.result, 'Call back')
    await agenda.change('reschedule', agenda.current)
})

test('refresh discards the previous recipient’s draft when the partner or phone changes', async () => {
    const Agenda = runInNewContext(source('components/agenda/agenda.js') + '\nCallAgenda', {
        owl: {Component: class {}, hooks: {}, tags: {xml: () => ""}}, Dialog: class {}, registry: {category: () => ({add() {}})},
    })
    let row = {id: 7, partner_id: 1, number: '501', date: '2026-01-10'}
    const agenda = Object.assign(Object.create(Agenda.prototype), {
        sequence: 0, state: {rows: [], drafts: {}},
        orm: {call: async () => ({rows: [row], methods: []})},
    })
    await agenda.load()
    for (const change of [{partner_id: 2}, {number: '502'}]) {
        Object.assign(agenda.draft, {result: 'Private notes', follow: true, task: 'Quote'})
        row = {...row, ...change}
        await agenda.load()
        assert.equal(agenda.draft.result, '')
        assert.equal(agenda.draft.follow, false)
        assert.equal(agenda.draft.task, '')
    }
})

test('an agenda without a calling provider still allows rescheduling', async () => {
    const Agenda = runInNewContext(source('components/agenda/agenda.js') + '\nCallAgenda', {
        owl: {Component: class {}, hooks: {}, tags: {xml: () => ""}}, Dialog: class {}, registry: {category: () => ({add() {}})}, _t: text => text,
    })
    const requests = []
    const row = {id: 5, revision: 'original', date: '2026-01-10'}
    const agenda = Object.assign(Object.create(Agenda.prototype), {
        sequence: 0, state: {rows: [], drafts: {}, method: 'sip', offset: 0},
        notify: {add() {}},
        orm: {async call(_, method, args) {
            if (method === 'telnyx_agenda') return {rows: [row], methods: []}
            requests.push([method, ...args])
        }},
    })
    await agenda.load()
    assert.equal(agenda.current.id, 5)
    assert.equal(agenda.state.method, '')
    agenda.draft.date = '2026-01-11'
    await agenda.change('reschedule', agenda.current)
    assert.deepEqual(requests, [['telnyx_agenda_reschedule', 5, 'original', '2026-01-11']])
})

test('completing an activity during its call releases Call for the next activity', async () => {
    const cleared = []
    const Agenda = runInNewContext(source('components/agenda/agenda.js') + '\nCallAgenda', {
        owl: {Component: class {}, hooks: {}, tags: {xml: () => ""}}, Dialog: class {}, registry: {category: () => ({add() {}})}, _t: text => text,
        clearTimeout: id => cleared.push(id),
    })
    const first = {id: 5, revision: 'a', date: '2026-01-10'}
    const next = {id: 6, revision: 'b', date: '2026-01-10'}
    let rows = [first, next]
    const agenda = Object.assign(Object.create(Agenda.prototype), {
        sequence: 0, timer: 31, state: {rows: [], drafts: {}, offset: 0, waiting: false},
        notify: {add() {}},
        orm: {async call(_, method) {
            if (method === 'telnyx_agenda') return {rows, methods: []}
            rows = rows.slice(1)
        }},
    })
    await agenda.load()
    agenda.state.waiting = 5
    agenda.draft.result = 'Agreed'
    await agenda.change('finish', agenda.current)
    assert.equal(agenda.state.waiting, false)
    assert.deepEqual(cleared, [31])
    // Completing a different activity must keep watching the live call.
    rows = [next]
    agenda.state.waiting = 5
    await agenda.change('finish', agenda.current)
    assert.equal(agenda.state.waiting, 5)
})

test('Reschedule is disabled while a refresh would ignore the click', () => {
    const button = source('components/agenda/agenda.xml').match(/<button[^>]*>?\s*[^<]*this\.change\('reschedule'/)[0]
    assert.match(button, /t-att-disabled="[^"]*state\.loading/)
})

test('only one adapter subscribes to common bus notifications', () => {
    const subscriptions = []
    const adapter = runInNewContext(source('../../../connect/static/src/utils/notifications.js') + '\nPbxActionService', {
        registry: {category: () => ({add() {}})}, session: {uid: 1},
        AbstractService: {extend: service => service}, core: {serviceRegistry: {add() {}}},
    })
    adapter.start.call({_super() {}, call: (_, method, arg) => subscriptions.push([method, arg])})
    assert.deepEqual(subscriptions.map(s => s[0]), ['addChannel', 'addChannel', 'onNotification'])
    const events = []
    adapter._onNotification.call({
        connect_handle_notify: () => events.push('notify'),
        connect_handle_reload_view: () => events.push('reload'),
    }, [{message: {type: 'connect_notify'}}, {message: {type: 'reload_view'}}])
    assert.deepEqual(events, ['notify', 'reload'])
})
