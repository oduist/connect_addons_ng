// The shared call list and dashboard under the OWL release of Odoo 15. The
// mounted tests need it and jsdom on NODE_PATH:
//   npm install --prefix /tmp/owl1 @odoo/owl@1.4.11 jsdom
import test from "node:test"
import assert from "node:assert/strict"
import {readFileSync} from "node:fs"
import {createRequire} from "node:module"

const read = (path) => readFileSync(new URL("../static/src/" + path, import.meta.url), "utf8")
const VIEWS = ["components/calls/calls.xml", "components/dashboard/dashboard.xml",
    "services/active_calls/active_calls_popup.xml", "services/active_calls/active_calls_tray.xml"]
const require = createRequire(import.meta.url)

let JSDOM, owlPath
try {
    ({JSDOM} = require("jsdom"))
    owlPath = require.resolve("@odoo/owl").replace(/[^/]+$/, "owl.iife.js")
} catch {
    // The mounted tests below are skipped.
}
const mounted = {skip: owlPath ? false : "install @odoo/owl@1.4.11 and jsdom, then set NODE_PATH"}

test("templates use only what OWL 1 supports", () => {
    for (const path of VIEWS) {
        assert.doesNotMatch(read(path), /\st-out=|\st-portal=|\.bind=/, path)
        // "this" is the component only in event handlers.
        assert.doesNotMatch(read(path), /\s(?!t-on-)[\w.-]+="[^"]*\bthis\./, path)
    }
})

const flush = async () => {
    for (let i = 0; i < 6; i++) await new Promise((resolve) => setTimeout(resolve, 5))
}

function page(answers, panel) {
    const {window} = new JSDOM("<body></body>", {
        runScripts: "outside-only", pretendToBeVisual: true, url: "https://odoo.example.com/web"})
    window.eval(readFileSync(owlPath, "utf8") + "\nwindow.owl = owl")
    const {owl} = window
    // Developer mode checks the props of every component.
    owl.config.mode = "dev"
    const {document} = window
    const actions = []
    // OWL recognizes only arrays of its own page.
    const local = (value) => window.JSON.parse(JSON.stringify(value))
    const services = {
        orm: {
            call: async (model, method, args) => local(answers(method, args)), read: async () => local([]),
            searchRead: async () => local([{phone_number: "+12025550144"}]), search: async () => local([]),
        },
        action: {doAction: (action, options) => { actions.push(action); page.options = options }}, notification: {add() {}},
    }
    const xml = owl.tags.xml
    Object.assign(window, {
        useService: (name) => services[name],
        // As in web/core/utils/hooks of Odoo 15.
        onDestroyed(callback) {
            const component = owl.Component.current
            const destroy = component.__destroy
            component.__destroy = (...args) => { destroy.call(component, ...args); callback() }
        },
        user: {userId: 7}, _t: (text) => text,
        deserializeDateTime: (value) => value, formatDateTime: (value) => value,
        luxon: {DateTime: {fromISO: (value) => ({toLocaleString: () => value})}},
        registry: {category: () => ({add() {}, get: () => panel && panel(owl, xml)})},
        Many2XAutocomplete: class extends owl.Component {
            static template = xml`<button class="pick" t-esc="props.fieldString" t-on-click="pick"/>`
            pick() { this.props.update(local([{id: 4, display_name: "Ann"}])) }
        },
    })
    const load = (path, ...names) => {
        const source = read(path).replace(/^import .*$/gm, "").replace(/^export /gm, "")
        Object.assign(window, window.eval(`(() => {${source}\nreturn {${names.join(",")}}})()`))
    }
    load("components/calls/call_peer.js", "callPeer")
    load("components/calls/calls.js", "Calls")
    load("components/dashboard/metrics.js", "change", "duration", "trend")
    load("components/dashboard/dashboard.js", "CallDashboard")
    const qweb = new owl.QWeb()
    for (const path of VIEWS) qweb.addTemplates(read(path).replace(/<\?xml[^>]*>/, ""))
    owl.Component.env = {qweb}
    const texts = (selector) => [...document.querySelectorAll(selector)]
        .map((node) => node.textContent.replace(/\s+/g, " ").trim())
    return {
        window, owl, qweb, actions, texts, document,
        mount: (name, props) => owl.mount(window[name], {target: document.body, props}),
        async click(selector, index = 0) {
            const node = document.querySelectorAll(selector)[index]
            assert.ok(node, selector)
            node.click()
            await flush()
        },
    }
}

test("every template compiles", mounted, () => {
    const {window, qweb} = page(() => ({}))
    for (const path of VIEWS) {
        const nodes = new window.DOMParser().parseFromString(read(path), "text/xml").querySelectorAll("[t-name]")
        assert.ok(nodes.length, path)
        for (const node of nodes) {
            const name = node.getAttribute("t-name")
            assert.doesNotThrow(() => qweb._compile(name, {elem: qweb.templates[name].elem}), name)
        }
    }
})

test("the call list opens a call, dials it and returns", mounted, async () => {
    const row = {id: 3, caller: "+12025550144", called: "100", caller_user: false, called_users: [7, "Me"],
        partner: [9, "Acme, Carol"], partner_name: "Carol", started_at: "today", has_contact_number: true,
        duration_human: "01:05"}
    const {window, mount, texts, click, document} = page(() => [row])
    const bus = window.eval(`new (class extends EventTarget {
        trigger(name, detail) { this.dispatchEvent(new CustomEvent(name, {detail})) }
    })()`)
    const dialled = []
    bus.addEventListener("busPhoneMakeCall", ({detail}) => dialled.push(detail.phone))
    await mount("Calls", {bus})
    bus.trigger("busCallsGetCalls")
    await flush()
    assert.equal(texts(".card-identifier")[0], "Carol")
    assert.ok(document.querySelector(".o_favorite .fa-star"))
    await click(".info-card")
    assert.deepEqual(dialled, ["+12025550144"])
    await click(".partner-icon")
    assert.deepEqual(texts(".o_partner_name"), ["Carol", "+12025550144", "01:05"])
    await click(".o_call_detail_header i")
    assert.equal(texts(".o_phone_call_details").length, 0)
})

test("each row keeps its own party and a closed list stops listening", mounted, async () => {
    const row = (id, values) => ({id, caller: "101", called: "+12025550100", caller_user: [7, "Me"], called_users: [],
        partner: false, started_at: "today", has_contact_number: true, duration_human: "01:05", ...values})
    let rows = [row(1, {}), row(2, {called: "600", called_users: [7, "Me"]}),
        row(3, {caller: "102", called: "101", caller_user: [8, "Smith, Ann"], called_users: [7, "Me"]})]
    let requests = 0
    const {window, mount, texts, click, actions} = page((method, args) => {
        requests++
        return args[1] === 1 ? rows.filter((item) => item.id === args[0][0][2]) : rows
    })
    const bus = window.eval(`new (class extends EventTarget {
        trigger(name, detail) { this.dispatchEvent(new CustomEvent(name, {detail})) }
    })()`)
    const dialled = []
    bus.addEventListener("busPhoneMakeCall", ({detail}) => dialled.push(detail.phone))
    const list = await mount("Calls", {bus})
    bus.trigger("busCallsGetCalls")
    await flush()
    assert.deepEqual(texts(".card-identifier"), ["+12025550100", "600", "Smith, Ann"])
    await click(".info-card", 0)
    await click(".info-card", 2)
    assert.deepEqual(dialled, ["+12025550100", "102"])
    await click(".partner-icon", 0)
    await click(".fa-user-plus")
    assert.equal(actions.at(-1).context.default_phone, "+12025550100")
    // The contact form links the new contact to the call.
    rows = [row(1, {partner: [9, "Acme, Carol"], partner_name: "Carol"})]
    await page.options.onClose()
    await flush()
    assert.equal(texts(".o_partner_name")[0], "Carol")
    // A call that can no longer be read keeps its details.
    rows = []
    await page.options.onClose()
    await flush()
    assert.equal(texts(".o_partner_name")[0], "Carol")
    list.destroy()
    const before = requests
    bus.trigger("busCallsGetCalls")
    await page.options.onClose()
    await flush()
    assert.equal(requests, before)
})

test("the dashboard shows totals, filters calls and opens them", mounted, async () => {
    const day = (date, total) => ({date, total, incoming: total, outgoing: 0, handled: 0, seconds: 65, average: 65,
        period: [["create_date", ">=", date]]})
    const summary = {total: 4, incoming: 2, outgoing: 1, handled: 1, seconds: 260, average: 65}
    const requests = []
    const {window, mount, texts, click, actions} = page((method, args) => {
        requests.push(args)
        return {
            tz: "UTC", can_supervise: true, aggregate_only: false, recorded: 1, base: [], search_view: 5,
            current: {start: "2026-01-02", end: "2026-01-03", summary, domain: [["id", ">", 0]],
                days: [day("2026-01-02", 1), day("2026-01-03", 3)]},
            previous: {start: "2025-12-31", end: "2026-01-01", summary: {...summary, total: 2}, domain: [],
                days: [day("2025-12-31", 1), day("2026-01-01", 1)]},
            employees: [{id: 1, name: "Ann", count: 3, seconds: 60, filter: [["employee", "=", 1]]}], countries: [],
        }
    }, (owl, xml) => ({
        title: "Provider calls", selectors: () => [],
        component: class extends owl.Component {
            static template = xml`<button class="panel" t-on-click="props.open([], props.report.tz)"/>`
        },
    }))
    await mount("CallDashboard", {})
    assert.equal(texts("h1")[0], "Provider calls")
    assert.match(texts(".cd_stat")[0], /Conversations4\+100%vs 2/)
    await click(".panel")
    assert.equal(actions.at(-1).name, "UTC")
    await click(".cd_stat", 1)
    assert.equal(texts(".cd_heading h2")[0], "Incoming")
    await click(".cd_heading .btn-link")
    assert.deepEqual(JSON.parse(JSON.stringify(actions.at(-1).domain)), [["id", ">", 0], ["direction", "=", "incoming"]])
    await click(".cd_rank")
    assert.equal(actions.at(-1).name, "Ann")
    await click(".fa-sliders")
    await click(".pick")
    assert.equal(requests.at(-1)[3].employee, 4)
    await click(".btn-group button", 2)
    assert.equal(requests.at(-1)[4], 30)
})
