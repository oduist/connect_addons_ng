// The web phone under the OWL release of Odoo 15. The mounted tests need it and
// jsdom on NODE_PATH:
//   npm install --prefix /tmp/owl1 @odoo/owl@1.4.11 jsdom
import test from "node:test"
import assert from "node:assert/strict"
import {readFileSync, readdirSync} from "node:fs"
import {createRequire} from "node:module"

const ROOT = new URL("../static/src/", import.meta.url)
const read = (path) => readFileSync(new URL(path, ROOT), "utf8")
const VIEWS = ["phone", "contacts", "recents", "favorites", "icons", "tray"]
    .map((name) => `components/phone/${name}/${name}.xml`)
const ACTIONS = readdirSync(new URL("services/actions/", ROOT)).map((name) => "services/actions/" + name)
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
    for (const path of [...VIEWS, ...ACTIONS, "widgets/live_voice/live_voice.xml"]) {
        assert.doesNotMatch(read(path), /\st-out=|\st-portal=|\.bind=/, path)
        // "this" is the component only in event handlers.
        assert.doesNotMatch(read(path), /\s(?!t-on-)[\w.-]+="[^"]*\bthis\./, path)
    }
})

test("components do not depend on a constructor that OWL 1 runs after setup()", () => {
    for (const name of ["phone", "contacts", "recents", "favorites", "tray"]) {
        assert.doesNotMatch(read(`components/phone/${name}/${name}.js`), /^    constructor\(/m, name)
    }
})

const flush = async () => {
    for (let i = 0; i < 6; i++) await new Promise((resolve) => setTimeout(resolve, 5))
}

/** Open a page with OWL, the templates and the real components. */
function page() {
    const {window} = new JSDOM("<body></body>", {
        runScripts: "outside-only", pretendToBeVisual: true, url: "https://odoo.example.com/web"})
    window.eval(readFileSync(owlPath, "utf8") + "\nwindow.owl = owl")
    const {owl} = window
    const notices = []
    // OWL recognizes only arrays of its own page.
    const local = (value) => window.JSON.parse(JSON.stringify(value))
    const answer = (method) => {
        if (method === "search_directory") {
            return [{id: 1, name: "Ann <Baker>", exten_number: "101", user_id: 5},
                {id: 2, name: "Bob", exten_number: "", user_id: 6}]
        }
        if (method === "get_widget_calls") {
            return [{id: 3, caller: "+12025550144", called: "100", create_date: "2026-01-01 10:00:00",
                caller_user: false, called_users: [7, "Me"], partner: [9, "Acme, Carol"],
                status: "completed", duration_human: "01:05"}]
        }
        if (method === "api_get_partner") return {id: 9, name: "Carol"}
        return method === "get_softphone_recording_state" ? {state: "on", recording_ref: "RE1"} : {}
    }
    const services = {
        orm: {
            call: async (model, method) => local(answer(method)),
            searchRead: async (model) => local(model === "connect.favorite"
                ? [{id: 1, phone_number: "101", user: [5, "Ann"], partner: false, name: false},
                    {id: 2, phone_number: "+12025550155", user: false, partner: false, name: "Front desk"}]
                : [{id: 9, name: "Acme, Carol", phone: "+12025550144", mobile: false, email: false}]),
            search: async () => local([]),
        },
        action: {doAction() {}},
        notification: {add: (text) => notices.push(text)},
    }
    class ConnectBrand extends owl.Component {}
    ConnectBrand.template = owl.tags.xml`<button class="brand" t-on-click="props.onNavigate()"/>`

    class Emitter {
        handlers = {}
        on(name, handler) { (this.handlers[name] = this.handlers[name] || []).push(handler) }
        emit(name, ...args) { for (const handler of this.handlers[name] || []) handler(...args) }
    }
    class Call extends Emitter {
        constructor(state, from = "") {
            super()
            this.state = state
            this.sent = []
            this.customParameters = new Map()
            this.parameters = {From: from, CallSid: "CA" + "1".repeat(32)}
        }
        status() { return this.state }
        accept() { this.state = "open"; this.emit("accept", this) }
        disconnect() { this.state = "closed"; this.emit("disconnect", this) }
        reject() { this.state = "closed"; this.emit("reject", this) }
        mute(value) { this.sent.push("mute " + value) }
        sendDigits(key) { this.sent.push(key) }
    }
    const sdk = {dialled: null, device: null, call: null}
    class Device extends Emitter {
        state = "registered"
        audio = {incoming() {}}
        constructor() { super(); sdk.device = this }
        async register() { this.emit("registered") }
        updateToken() {}
        async connect({params}) {
            sdk.dialled = params.To
            sdk.call = new Call("connecting")
            return sdk.call
        }
    }
    const {hooks} = owl
    Object.assign(window, {
        Twilio: {Device}, BroadcastChannel: class { postMessage() {} },
        useService: (name) => services[name], user: {userId: 7}, session: {}, ConnectBrand,
        loadAssets: async () => {},
        // The two hooks Odoo 15 has in web/core/utils/hooks.js.
        onWillDestroy(callback) {
            const {component} = {component: owl.Component.current}
            const destroy = component.__destroy
            component.__destroy = (parent) => { callback(); destroy.call(component, parent) }
        },
        useEffect(effect, dependencies) {
            let current
            hooks.onMounted(() => { current = dependencies(); effect(...current) })
            hooks.onPatched(() => {
                const next = dependencies()
                if (next.some((value, i) => value !== current[i])) { current = next; effect(...next) }
            })
        },
        console: {...console, log() {}, warn() {}, error() {}},
    })
    const load = (path, ...names) => {
        const source = read(path).replace(/^import .*$/gm, "").replace(/^export /gm, "")
        Object.assign(window, window.eval(`(() => {${source}\nreturn {${names.join(",")}}})()`))
    }
    load("js/utils.js", "setFocus", "contactInitial", "contactTone", "dialTone", "browser")
    load("components/phone/phone/dial_number.js", "DIALABLE", "dialNumber")
    load("components/phone/phone/diagnostics.js", "voiceDiagnostic")
    load("components/phone/phone/voice_notes.js", "listenForVoiceNotes")
    load("components/phone/phone/whatsapp_dial.js", "prepareWhatsappDial")
    for (const [name, component] of [["recents", "Recents"], ["favorites", "Favorites"],
        ["contacts", "Contacts"], ["tray", "PhoneSysTray"], ["phone", "Phone"]]) {
        load(`components/phone/${name}/${name}.js`, component)
    }
    const qweb = new owl.QWeb()
    for (const path of VIEWS) qweb.addTemplates(read(path).replace(/<\?xml[^>]*>/, ""))
    owl.Component.env = {qweb}
    const bus = window.eval(`new (class extends EventTarget {
        trigger(name, detail) { this.dispatchEvent(new CustomEvent(name, {detail})) }
    })()`)
    const {document} = window
    const $ = (selector) => document.querySelector(selector)
    const texts = (selector) => [...document.querySelectorAll(selector)]
        .map((node) => node.textContent.replace(/\s+/g, " ").trim())
    return {
        window, owl, bus, sdk, Call, notices, $, texts,
        load,
        mount: (name, props) => owl.mount(window[name], {target: document.body, props: {bus, ...props}}),
        async click(selector) {
            const node = $(selector)
            assert.ok(node, selector)
            node.click()
            await flush()
        },
        async type(selector, value) {
            const input = $(selector)
            input.value = value
            input.dispatchEvent(new window.InputEvent("input", {data: value, bubbles: true}))
            await flush()
        },
    }
}

async function openPhone() {
    const env = page()
    await env.mount("PhoneSysTray")
    await env.mount("Phone", {token_data: {token: "test", exten: "100", record_calls: true, outgoing: true}})
    await env.click(".toggle-phone")
    return env
}

test("every template compiles", mounted, () => {
    const {window, owl} = page()
    const {qweb} = owl.Component.env
    for (const path of VIEWS) {
        const names = [...new window.DOMParser().parseFromString(read(path), "text/xml").querySelectorAll("[t-name]")]
            .map((node) => node.getAttribute("t-name"))
        assert.ok(names.length, path)
        for (const name of names) assert.doesNotThrow(() => qweb._compile(name, {elem: qweb.templates[name].elem}), name)
    }
    for (const path of ACTIONS) {
        for (const [, source] of read(path).matchAll(/static template = xml`([^`]*)`/g)) {
            qweb.addTemplate(path, source)
            assert.doesNotThrow(() => qweb._compile(path, {elem: qweb.templates[path].elem}), path)
        }
    }
})

test("form widgets mount and use the services of the web client", mounted, async () => {
    const env = page()
    const {window, owl, texts, type, click, $} = env
    const widgets = {}
    Object.assign(window, {
        standardFieldProps: {}, registerField: (name, {component}) => { widgets[name] = component },
        useBus() {}, _t: (text) => text, ConfirmationDialog: {},
    })
    owl.Component.env.qweb.addTemplates(read("widgets/live_voice/live_voice.xml").replace(/<\?xml[^>]*>/, ""))
    env.load("services/actions/history_rows.js", "historyRows", "selectHistoryRow")
    for (const path of ACTIONS) if (path !== "services/actions/history_rows.js") env.load(path)
    env.load("widgets/live_voice/live_voice.js")
    const sid = "CA" + "a".repeat(32)
    const updates = []
    const record = {
        resId: 3, model: {}, load() {}, update: (changes) => updates.push(changes),
        data: {
            twilio_rcs_variables: '{"name": "Max"}', port_pin_required: true,
            twilio_call_search_result: JSON.stringify({more: false, rows: [
                {sid, time: "10:00", direction: "inbound", status: "completed", parent: ""}]}),
        },
    }
    const fields = {
        twilio_voice_note: "a", twilio_consult: "b", twilio_sender_verification: "c", connect_twilio_live: "d",
        twilio_port_in: "port_pin_required", twilio_rcs_variables: "twilio_rcs_variables",
        twilio_history_preview: "twilio_call_search_result",
    }
    assert.deepEqual(Object.keys(widgets).sort(), Object.keys(fields).sort())
    for (const [name, component] of Object.entries(widgets)) {
        await owl.mount(component, {target: window.document.body, props: {record, name: fields[name], readonly: false}})
    }
    await flush()
    assert.equal($("input[data-variable=name]").value, "Max")
    assert.match(texts("tbody tr")[0], new RegExp(sid))
    await click("tbody button")
    assert.equal(updates.at(-1).twilio_recover_sid, sid)
    await type("[aria-label='Colleague extension']", "101")
    assert.equal(texts("button").filter((text) => text === "Hold and Consult").length, 1)
})

test("the tray opens the phone and the brand closes it", mounted, async () => {
    const {$, texts, click} = await openPhone()
    assert.ok(!$(".o_connect_softphone").classList.contains("o_hide"))
    assert.match(texts(".o_csp_hd")[0], /Connect.*ext 100/)
    assert.equal(texts(".o_csp_key").length, 12)
    await click(".brand")
    assert.ok($(".o_connect_softphone").classList.contains("o_hide"))
})

test("typing finds colleagues and customers", mounted, async () => {
    const {texts, type, $, click, notices, sdk} = await openPhone()
    await type(".o_csp_val", "a")
    assert.deepEqual(texts(".o_csp_row"), ["Ann <Baker>101", "BobNo extension", "Acme, Carol+12025550144"])
    assert.equal($(".o_csp_row mark").textContent, "A")
    await click(".o_csp_row[title='No extension']")
    assert.match(notices.at(-1), /no number or extension/)
    await click(".o_csp_row[title='Call 101']")
    assert.equal(sdk.dialled, "101")
})

test("recent calls and favourites", mounted, async () => {
    const {texts, type, click, bus, sdk} = await openPhone()
    await click(".o_csp_tab[title=Recent]")
    assert.match(texts(".o_csp_row")[0], /CarolIncoming· 01:05/)
    await type(".o_csp_search input[placeholder='Search calls']", "nobody")
    assert.match(texts(".o_csp_empty").at(-1), /No call matches “nobody”/)
    await click(".o_csp_tab[title=Favourites]")
    // The list left behind must not answer the bus any more.
    bus.trigger("busCallsGetCalls")
    await flush()
    assert.deepEqual(texts(".o_csp_favcell"), ["Ann101", "FFront desk+12025550155"])
    assert.match(texts(".o_csp_callerid")[0], /show 100/)
    await click(".o_csp_favcell:last-child")
    assert.equal(sdk.dialled, "+12025550155")
})

test("a dialled call shows its controls until it ends", mounted, async () => {
    const {texts, click, type, sdk, $} = await openPhone()
    for (const key of "101") await click(`.o_csp_key[aria-label='${key}']`)
    await click(".o_csp_fab[title=Call]")
    assert.equal(sdk.dialled, "101")
    assert.match(texts(".o_csp_stage")[0], /Connecting/)
    sdk.call.accept()
    await flush()
    assert.match(texts(".o_csp_stage")[0], /00:00:00.*Recording/)
    assert.deepEqual(texts(".o_csp_ctrl"), ["Forward", "Keypad", "Contact", "Mute", "Stop rec"])
    await click("[title='Mute microphone']")
    await click("[title='Send tones']")
    await click(".o_csp_key[aria-label='5']")
    assert.deepEqual(sdk.call.sent, ["mute true", "5"])
    await click(".o_csp_hang_quiet")
    await click("[title='Forward the call']")
    assert.match(texts(".o_csp_hd")[0], /Forward to/)
    const search = ".o_csp_search input[placeholder='Name, number or extension']"
    assert.ok($(search), "the picker has its own search box")
    await type(search, "ann")
    assert.match(texts(".o_csp_row").at(-1), /Forward to what you typed/)
    await click("[title='Cancel forward']")
    const {call} = sdk
    await click(".o_csp_hang")
    assert.equal(call.status(), "closed")
    await new Promise((resolve) => setTimeout(resolve, 150))
    assert.equal(texts(".o_csp_key").length, 12)
})

test("an incoming call can be answered or declined", mounted, async () => {
    const {texts, click, sdk, Call, $} = await openPhone()
    const first = new Call("pending", "+12025550144")
    sdk.device.emit("incoming", first)
    await flush()
    assert.match(texts(".o_csp_stage")[0], /Carol.*\+12025550144.*Ringing/)
    await click(".o_csp_ans_yes")
    assert.equal(first.status(), "open")
    assert.match(texts(".o_csp_hd")[0], /On a call/)
    first.disconnect()
    await new Promise((resolve) => setTimeout(resolve, 150))
    const second = new Call("pending", "+12025550144")
    sdk.device.emit("incoming", second)
    await flush()
    await click(".o_csp_ans_no")
    assert.equal(second.status(), "closed")
    assert.equal($(".o_csp_answerbar"), null)
})
