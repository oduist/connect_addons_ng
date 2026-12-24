import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {runInNewContext} from 'node:vm'

const source = name => readFileSync(new URL('../static/src/' + name, import.meta.url), 'utf8')
    .replace(/^import .*$/gm, '').replace(/^export /gm, '')

test('refresh follows a changed deadline without dropping notes or resubmitting the old date', async () => {
    const Agenda = runInNewContext(source('components/agenda/agenda.js') + '\nCallAgenda', {
        Component: class {}, Dialog: class {}, registry: {category: () => ({add() {}})},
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

test('an agenda without a calling provider still allows rescheduling', async () => {
    const Agenda = runInNewContext(source('components/agenda/agenda.js') + '\nCallAgenda', {
        Component: class {}, Dialog: class {}, registry: {category: () => ({add() {}})}, _t: text => text,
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

test('only one adapter subscribes to common bus notifications', () => {
    for (const twilio of [false, true]) {
        const service = runInNewContext(source('services/actions/actions.js') + '\npbxActionService', {
            registry: {category: () => ({add() {}, contains: key => twilio && key === 'connectActionService'})},
            user: {userId: 1}, owl: {},
        })
        const subscriptions = []
        service.start({}, {bus_service: {addChannel() {}, subscribe: key => subscriptions.push(key)}})
        assert.deepEqual(subscriptions, twilio ? [] : ['connect_notify', 'reload_view'])
    }
})
