// The Telnyx client under the OWL release of Odoo 15 (1.4.11). It compiles a
// template on first use, so OWL 2 syntax passes every server test and then
// leaves the user without a phone. See owl1.mjs for the mounted tests.
import test from "node:test"
import assert from "node:assert/strict"
import {assets, flush, mounted, page, read} from "./owl1.mjs"

const MODULES = ["connect_telnyx", "connect_telnyx_website"]
const files = extension => MODULES.flatMap(module => assets(module, extension)).filter(path => !path.includes("/lib/"))

// QWeb.DIRECTIVE_NAMES and the hooks of OWL 1.4.11.
const DIRECTIVES = new Set(["as", "att", "attf", "call", "debug", "elif", "else", "esc", "foreach", "if", "key", "log",
    "model", "name", "on", "props", "raw", "ref", "set", "slot", "tag", "transition", "translation", "value"])
const HOOKS = new Set(["onMounted", "onPatched", "onWillPatch", "onWillStart", "onWillUnmount", "onWillUpdateProps",
    "useComponent", "useContext", "useEnv", "useExternalListener", "useRef", "useState", "useSubEnv"])

/** Return what OWL 1 rejects or silently ignores in template source. */
function problems(xml) {
    const found = []
    for (const [, tag, attributes] of xml.matchAll(/<([\w.-]+)((?:\s+[^\s=>/]+\s*=\s*(?:"[^"]*"|'[^']*'))*)\s*\/?>/g)) {
        for (const [, name, value] of attributes.matchAll(/([^\s=]+)\s*=\s*"([^"]*)"/g)) {
            if (name.startsWith("t-") && !DIRECTIVES.has(name.slice(2).split(/[-.]/)[0])) found.push(name)
            if (/^[A-Z]/.test(tag) && !name.startsWith("t-") && !/^\w+$/.test(name)) found.push(name)
            // "this" is the component only in event handlers.
            if (!name.startsWith("t-on-") && name.startsWith("t-") && /\bthis\./.test(value)) found.push(`${name}="${value}"`)
            // OWL 1 joins the words of "new Date()".
            if (name.startsWith("t-") && /\bnew /.test(value)) found.push(`${name}="${value}"`)
            // The input handler keeps the object it got on the first render.
            if (name.startsWith("t-model") && !/^state\.\w+$/.test(value)) found.push(`${name}="${value}"`)
        }
        if (tag === "Dialog") found.push("<Dialog>")
    }
    return found
}

test("templates use only what OWL 1 supports", () => {
    const templates = files(".xml")
    assert.ok(templates.length >= 14)
    for (const path of templates) assert.deepEqual(problems(read(path)), [], path)
    for (const path of files(".js")) {
        for (const [, xml] of read(path).matchAll(/xml`([^`]*)`/g)) assert.deepEqual(problems(xml), [], path)
    }
})

test("components use hooks, imports and props that Odoo 15 has", () => {
    for (const path of files(".js")) {
        const source = read(path)
        for (const [, names, owner] of source.matchAll(/const \{([^}]*)\} = owl(\.\w+)?;/g)) {
            for (const name of names.split(",").map(item => item.trim())) {
                assert.ok(owner === ".hooks" ? HOOKS.has(name) : owner === ".tags" ? name === "xml" : name === "Component",
                    `${path}: ${name}`)
            }
        }
        // OWL 1 runs setup() before the constructor of a subclass continues.
        if (/extends (?:Component|Dialog)\b/.test(source)) assert.doesNotMatch(source, /^    constructor\(/m, path)
        assert.doesNotMatch(source, /["']\*["']: true|dialogData|useChildSubEnv|["']@odoo\/owl["']/, path)
        assert.doesNotMatch(source, /@web\/(?:core\/(?:network|user|confirmation_dialog|browser\/router)|views\/)/, path)
    }
})

test("the check notices OWL 2 syntax", () => {
    assert.deepEqual(problems(`<div t-on-click="() => this.go()"><Child t-if="a and b" go="go"/><input t-model="state.a"/></div>`), [])
    for (const bad of [`<b t-out="a"/>`, `<t t-portal="'body'"/>`, `<Child onClose.bind="close"/>`, `<Dialog title="a"/>`,
        `<b t-att-title="this.a"/>`, `<Child title.translate="A"/>`, `<input t-model="edit.date"/>`, `<b t-esc="new Date(a)"/>`]) {
        assert.equal(problems(bad).length, 1, bad)
    }
})

test("every template compiles", mounted, () => {
    const {qweb, names} = page()
    for (const [name, path] of Object.entries(names).filter(([name]) => name.startsWith("connect_telnyx"))) {
        let code
        assert.doesNotThrow(() => { code = String(qweb._compile(name, {elem: qweb.templates[name].elem})) }, `${path} ${name}`)
        assert.ok(!/\butils\./.test(code) || /let utils = /.test(code), `${path} ${name} uses "this" without its helper`)
    }
    for (const name of ["phone", "FlowDesigner", "AccountChange", "ConfirmationFooter"]) {
        assert.ok(names["connect_telnyx." + name], name)
    }
})

// ---------------------------------------------------------------- the phone

function softphone(env) {
    const {window} = env
    const sdk = {calls: [], clients: []}
    const session = {calls: {}}
    let next = 0
    class Call {
        constructor(direction, options) {
            const id = "call-" + (++next)
            Object.assign(this, {id, direction, options, session, sent: [], state: direction === "inbound" ? "ringing" : "trying",
                telnyxIDs: {telnyxCallControlId: "v3:" + id, telnyxSessionId: "session-" + id}})
            session.calls[id] = this
            sdk.calls.push(this)
        }
        move(state) {
            this.state = state
            sdk.client.emit("telnyx.notification", {type: "callUpdate", call: this})
            return true
        }
        async hold() { return this.move("held") }
        async unhold() { return this.move("active") }
        async answer() { return this.move("active") }
        async hangup() { this.move("hangup") }
        muteAudio() { this.muted = true }
        unmuteAudio() { this.muted = false }
        dtmf(key) { this.sent.push(key) }
    }
    window.TelnyxWebRTC = {TelnyxRTC: class {
        constructor(options) { this.options = options; this.handlers = {}; sdk.client = this; sdk.clients.push(this) }
        on(name, handler) { this.handlers[name] = handler }
        emit(name, value) { this.handlers[name]?.(value) }
        enableMicrophone() {}
        clearReconnectToken() {}
        hasAutoReconnect() { return true }
        async connect() { this.emit("telnyx.ready") }
        async disconnect() {}
        newCall(options) { return new Call("outbound", options) }
    }}
    Object.assign(window, {RTCPeerConnection: class {}, isSecureContext: true})
    sdk.ring = (number, headers = []) => {
        const call = new Call("inbound", {remoteCallerNumber: number, customHeaders: headers})
        call.move("ringing")
        return call
    }
    return sdk
}

const ANSWERS = {
    telnyx_phone_context: {scope: "one"},
    get_telnyx_client_token: {token: "test", scope: "one", sip_domain: "demo.sip.example.com"},
    telnyx_countries: [{code: "US", prefix: 1, name: "United States"}],
    telnyx_normal_number: number => number,
    telnyx_dial_destination: number => number,
    telnyx_caller: number => number === "+12025550144" ? {partner: {id: 9, name: "Ann <Baker>"}} : {},
    telnyx_directory: {users: [{id: 1, name: "Bob", exten_number: "102", user: [5], status: "online", status_label: "Online"}],
        partners: [{id: 9, name: "Ann <Baker>", phone_sanitized: "+12025550144"}], normalized: "+12025550144"},
    telnyx_transfer_directory: [{id: 1, name: "Bob", exten_number: "102", user_id: 5}],
    telnyx_transfer_contacts: [],
    supervision_notice: null,
    telnyx_prepare_consultation: "*98*000000000000001",
    telnyx_consultation_status: "ready",
    get_widget_calls: [],
    telnyx_number_card: {number: "+12025550144", recent: [], documents: []},
    "read connect.favorite": [{id: 1, phone_number: "102", user: [5, "Bob"], partner: false, name: false},
        {id: 2, phone_number: "+12025550144", user: false, partner: [9, "Acme, Ann"], name: false},
        {id: 3, phone_number: "+12025550155", user: false, partner: false, name: "Front desk"}],
    "read res.partner": [{id: 9, name: "Ann"}],
}

async function openPhone(token = {}, answers = {}) {
    const env = page({...ANSWERS, ...answers})
    const sdk = softphone(env)
    const {ConnectEventBus} = env.load("@connect/utils/event_bus")
    const bus = new ConnectEventBus()
    const {Phone} = env.load("@connect_telnyx/components/phone/phone/phone")
    const {PhoneSysTray} = env.load("@connect_telnyx/components/phone/tray/tray")
    await env.mount(PhoneSysTray, {bus})
    const phone = await env.mount(Phone, {bus, token_data: env.local({scope: "one", ...token})})
    await env.click(".toggle-phone")
    return Object.assign(env, {sdk, phone, phoneBus: bus})
}
const TITLE = ".o_tnx_conversation .o_phone_call_details"

test("the phone registers, opens from the tray and closes from the brand", mounted, async t => {
    const env = await openPhone()
    t.after(() => env.phone.destroy())
    assert.equal(env.sdk.client.options.login_token, "test")
    assert.match(env.texts(".o_tnx_health")[0], /Ready/)
    assert.ok(!env.$(".o_root_connect_phone").classList.contains("o_hide"))
    assert.ok(env.$("#connect-telnyx-remote-audio") && env.$("#connect-telnyx-remote-audio-second"))
    assert.equal(env.texts(".o_keypad_button").length, 12)
    assert.match(env.texts(".o_tnx_country option")[1], /US \+1/)
    await env.click(".o_connect_brand_phone")
    await env.click(".o_header_close")
    assert.ok(env.$(".o_root_connect_phone").classList.contains("o_hide"))
    assert.deepEqual(env.errors, [])
})

test("an outgoing call connects, is held, muted and sends tones", mounted, async t => {
    const env = await openPhone()
    t.after(() => env.phone.destroy())
    const {sdk, click, texts, $} = env
    for (const key of "102") await click(`.o_keypad_button[data-key='${key}']`)
    assert.match(texts(".o_tnx_results tr")[0], /Bob.*102.*Online/)
    await click(".o_tnx_call[title=Call]")
    const [call] = sdk.calls
    assert.equal(call.options.destinationNumber, "sip:102@demo.sip.example.com")
    assert.match(texts(TITLE)[0], /102/)
    assert.equal($(".o_tnx_footer button[aria-label=Hold]"), null)
    call.move("active")
    await flush()
    assert.match(texts(TITLE)[0], /00:00:00/)
    await click("button[aria-label=Hold]")
    assert.equal(call.state, "held")
    assert.match(texts(".o_header_title")[0], /On hold/)
    await click("button[aria-label=Resume]")
    assert.equal(call.state, "active")
    await click("button[aria-label='Mute Microphone']")
    assert.equal(call.muted, true)
    await click("button[aria-label=DTMF]")
    await click(".o_keypad_button[data-key='5']")
    assert.deepEqual(call.sent, ["5"])
    await click("button[aria-label='End Call']")
    assert.equal(call.state, "hangup")
    assert.ok(!$(".o_tnx_footer button[aria-label=Hold]"))
    assert.deepEqual(env.errors, [])
})

test("an incoming call shows the contact and can be answered, forwarded or declined", mounted, async t => {
    const env = await openPhone({}, {forward_softphone_call: true})
    t.after(() => env.phone.destroy())
    const {sdk, click, texts, type, $} = env
    const call = sdk.ring("+12025550144")
    await flush()
    assert.match(texts(TITLE)[0], /Ann <Baker>.*\+12025550144/)
    await click("button[title=Accept]")
    assert.equal(call.state, "active")
    await click("button[aria-label=Forward]")
    await type(".o_tnx_results input", "bob")
    await click(".o_tnx_results button[title='Forward to 102']")
    assert.deepEqual(env.called("forward_softphone_call"), [[{provider: "telnyx", channel_sid: "v3:call-1", number: "102"}]])
    await call.hangup()
    await flush()
    const second = sdk.ring("+12025550199")
    await flush()
    await click("button[title=Reject]")
    assert.equal(second.state, "hangup")
    assert.ok($("button[title=Accept]").classList.contains("o_hide"))
    assert.deepEqual(env.errors, [])
})

test("a consultation holds the caller and completes the transfer", mounted, async t => {
    const env = await openPhone({}, {telnyx_complete_consultation: true})
    t.after(() => env.phone.destroy())
    const {sdk, click, texts, type} = env
    const caller = sdk.ring("+12025550144")
    await flush()
    await click("button[title=Accept]")
    await click("button[aria-label='Second call']")
    await type("#tnx_second_number", "bob")
    await click(".o_tnx_waiting .btn-link", "Bob")
    await flush()
    assert.equal(caller.state, "held")
    const colleague = sdk.calls[1]
    assert.match(colleague.options.destinationNumber, /^sip:\*98\*/)
    colleague.move("active")
    await flush(8)
    assert.match(texts(".o_tnx_waiting")[0], /Ann|12025550144/)
    assert.match(texts(".o_tnx_waiting").join(" "), /On hold/)
    env.answers.telnyx_consultation_status = "connected"
    await click("button", "Complete transfer")
    assert.equal(env.called("telnyx_complete_consultation").length, 1)
    await new Promise(resolve => setTimeout(resolve, 1000))
    assert.ok(env.notices.includes("Transfer completed."))
    assert.deepEqual(env.errors, [])
})

test("a button rendered for an earlier line does nothing", mounted, async t => {
    const env = await openPhone()
    t.after(() => env.phone.destroy())
    const {sdk, click, $} = env
    const first = sdk.ring("+12025550144")
    await flush()
    await click("button[title=Accept]")
    await click("button[aria-label=Hold]")
    const second = sdk.ring("+12025550199")
    await flush()
    // The SDK drops the active line. OWL has not painted the change yet.
    const end = $("button[aria-label='End Call']")
    env.phone._finishLine(env.phone.session)
    end.click()
    assert.equal(second.state, "ringing")
    assert.equal(first.state, "held")
    await flush()
    await click("button[title=Reject]")
    assert.equal(second.state, "hangup")
})

test("tabs of the phone show contacts, favorites and history", mounted, async t => {
    const env = await openPhone({}, {get_widget_calls: [{id: 3, caller: "+12025550144", called: "100", create_date: "", started_at: "",
        caller_user: false, called_users: [7, "Me"], partner: [9, "Ann"], status: "completed", duration_human: "01:05"}]})
    t.after(() => env.phone.destroy())
    const {click, texts, type, sdk} = env
    await click("button[title=Contacts]")
    await type(".o_tnx_results input", "a")
    assert.deepEqual(texts(".o_tnx_results tr").map(row => row.slice(0, 5)), ["Bob10", "Ann <"])
    await click(".o_tnx_results td.o_contact_info[title='Number details']")
    assert.equal(env.called("telnyx_number_card").length, 1)
    await env.click(".modal .close")
    await click("button[title=Favorites]")
    const rows = texts(".o_favorites_table tr")
    assert.match(rows[0], /Bob.*102/)
    assert.match(rows[1], /^Ann\+12025550144/)
    assert.match(rows[2], /Front desk/)
    assert.deepEqual([...env.window.document.querySelectorAll(".o_favorites_table img")].map(img => img.getAttribute("src").split("=")[1]?.split("&")[0]),
        ["res.users", "res.partner", undefined])
    await click("button[title=History]")
    assert.match(texts(".o_body_phone").join(" "), /Ann/)
    await click("button[title=Favorites]")
    await click(".o_favorites_table tr")
    assert.equal(sdk.calls[0].options.destinationNumber, "sip:102@demo.sip.example.com")
    assert.deepEqual(env.errors, [])
})

test("phone checks follow the registration while the dialog is open", mounted, async t => {
    const env = await openPhone()
    t.after(() => env.phone.destroy())
    await env.click(".o_tnx_health")
    assert.equal(env.texts(".modal h4")[0], "Phone checks")
    assert.match(env.texts(".o_telnyx_checks")[0], /Phone connection\s*Ready/)
    env.sdk.client.emit("telnyx.error", {error: {code: 48001}})
    await flush()
    assert.match(env.texts(".o_telnyx_checks")[0], /Phone connection\s*Reconnecting/)
    await env.click(".modal .close")
    assert.equal(env.$(".modal"), null)
    assert.deepEqual(env.errors, [])
})

test("the practice phone rings without a network", mounted, async t => {
    const env = await openPhone({practice: true})
    t.after(() => env.phone.destroy())
    await env.click(".o_tnx_health")
    await env.click(".modal .btn-primary", "Simulate incoming call")
    assert.match(env.texts(TITLE)[0], /0000/)
    await env.click("button[title=Accept]")
    await env.click("button", "Sample AI briefing")
    assert.match(env.texts(".o_tnx_briefing section")[0], /Caller.*repair appointment/)
    await env.click("button[title='Mini phone']")
    assert.match(env.texts(".o_tnx_mini_phone")[0], /0000.*Practice/)
    assert.equal(env.sdk.clients.length, 0)
    assert.deepEqual(env.errors, [])
})

test("another tab shows the call and sends its commands", mounted, async t => {
    const env = await openPhone()
    t.after(() => env.phone.destroy())
    const commands = []
    Object.assign(env.phone.peers, {command: (...args) => { commands.push(args[0]); return true }})
    env.phone.state.health.role = "peer"
    env.phone.state.remote = env.local({id: "a", number: "+12025550144", accepted: true, mine: true, held: false, muted: false,
        two: true, waiting: true, capture: {state: "off", supported: true}})
    await flush()
    for (const label of ["Mute", "Hold", "Hold and answer", "Record", "Return controls", "End call"]) {
        await env.click(".o_tnx_remote button", label)
    }
    assert.deepEqual(commands, ["mute", "hold", "switch", "record", "return", "end"])
    assert.deepEqual(env.errors, [])
})

test("a supervision request, a conference and captions render on the phone", mounted, async t => {
    const env = await openPhone({hostConference: true}, {
        supervision_notice: {id: 4, mode: "whisper", state: "asking", supervisor: "Eve"}, answer_supervision: true,
        participants: {canInvite: true, participants: []}})
    t.after(() => env.phone.destroy())
    const {sdk, click, texts} = env
    sdk.ring("+12025550144")
    await flush()
    await click("button[title=Accept]")
    await flush()
    assert.match(texts(".o_tnx_waiting")[0], /Eve.*Coach.*private coaching/)
    await click(".o_tnx_waiting button", "Allow")
    assert.deepEqual(env.called("answer_supervision"), [[4, "v3:call-1", "whisper", true]])
    env.phone.state.briefing = env.local({live: true, lines: ["Second", "First"]})
    env.phone.state.capture = env.local({state: "on", supported: true, voice: "fake"})
    await flush()
    assert.match(texts(".o_tnx_conversation")[0], /Possible synthetic voice/)
    env.phone.state.roomStage = "connected"
    env.phone.session.room = {stage: "connected"}
    await flush()
    assert.match(texts(".o_tnx_waiting").join(" "), /You are hosting/)
    assert.deepEqual(env.errors, [])
})

// -------------------------------------------------------------- the dialogs

test("a number card opens records, messages and the caller check", mounted, async () => {
    const documents = [{key: "sale", label: "Orders", count: 2, create: "New quotation"}]
    const env = page({
        telnyx_begin_verification: {reference: "ABC", page: "https://odoo.example.com/telnyx/verify"},
        telnyx_verification_selection: {model: "sale.order", domain: []}, telnyx_open_verified: {waiting: true},
        telnyx_number_card: {number: "+12025550144", recent: [], documents: []},
    })
    const {NumberCard} = env.load("@connect_telnyx/components/phone/contacts/number_card")
    const called = []
    env.services.dialog.add(NumberCard, {busy: false, call: number => called.push(number), card: env.local({
        number: "+12025550144", partner: {id: 9, name: "Ann"}, sms: true, mail: true, documents, verifyDocuments: true,
        verifyChannels: ["sms", "call"], recent: [{id: 3, direction: "incoming", create_date: "today", status: "completed", duration_human: "1:00"}],
    })})
    await flush()
    assert.match(env.texts(".modal main")[0], /Ann.*\+12025550144.*Orders.*2.*today.*completed.*1:00/)
    await env.type(".o_tnx_documents select", "call", "change")
    await env.click("[data-open=sale]")
    assert.equal(env.window.legacy[0].resModel, "sale.order")
    env.window.legacy[0].onSelected([12])
    await flush()
    assert.match(env.texts(".modal main").at(-1), /second, private voice call.*Never ask for the code/)
    await env.click(".modal footer .btn-primary", "Request verification call")
    assert.deepEqual(env.called("telnyx_begin_verification"), [[9, "sale", 12, true, "call"]])
    assert.match(env.texts(".o_tnx_documents")[0], /Voice call.*ABC/)
    await env.click(".o_tnx_documents button", "Check and open")
    assert.match(env.texts(".o_tnx_documents")[0], /Waiting for the caller\. The code expires/)
    await env.click(".modal button", "SMS")
    assert.equal(env.actions.at(-1).res_model, "sms.composer")
    await env.click(".modal button", "Log a call")
    assert.equal(env.dialogs.at(-1).name, "ManualCall")
    env.dialogs.at(-1).component.close()
    await env.click(".modal .btn-primary", "Call")
    assert.deepEqual(called, ["+12025550144"])
    assert.deepEqual(env.called("telnyx_cancel_verification"), [["ABC"]])
    assert.deepEqual(env.errors, [])
})

test("a confirmation reports each way of closing it", mounted, async () => {
    const env = page()
    const {ConfirmationDialog} = env.load("@connect_telnyx/js/dialogs")
    const seen = []
    const open = () => env.services.dialog.add(ConfirmationDialog, {title: "Sure?", body: "One\ntwo", confirmLabel: "Do it",
        confirm: () => seen.push("confirm"), cancel: () => seen.push("cancel"), dismiss: () => seen.push("dismiss")})
    for (const [selector, text] of [["footer button", "Do it"], ["footer button", "Cancel"], [".close"]]) {
        open()
        await flush()
        assert.equal(env.$(".modal p").textContent, "One\ntwo")
        await env.click(selector, text)
        assert.equal(env.$(".modal"), null)
    }
    assert.deepEqual(seen, ["confirm", "cancel", "dismiss"])
    assert.deepEqual(env.errors, [])
})

test("the device picker, the call log and the participants work as dialogs", mounted, async () => {
    const env = page({telnyx_log_call: 21})
    const {chooseCallingDevice} = env.load("@connect_telnyx/widgets/device/call_method")
    const choice = chooseCallingDevice(env.services.dialog, "+12025550144",
        env.local([{id: "client", name: "Web phone"}, {id: "sip", name: "Desk phone"}]), env.services.orm)
    await flush()
    assert.equal(env.texts(".modal h4")[0], "Call using")
    await env.click(".modal button", "Desk phone")
    assert.equal((await choice).id, "sip")

    const {ManualCall} = env.load("@connect_telnyx/components/agenda/agenda")
    const saved = []
    env.services.dialog.add(ManualCall, {number: "+12025550144", saved: id => saved.push(id)})
    await flush()
    await env.type("#tnx_manual_summary", "Agreed")
    await env.type("#tnx_manual_result", "busy", "change")
    assert.equal(env.$("#tnx_manual_duration"), null)
    env.$(".o_tnx_manual").dispatchEvent(new env.window.Event("submit", {bubbles: true, cancelable: true}))
    await flush()
    assert.deepEqual(env.called("telnyx_log_call"), [["+12025550144", "outgoing", "busy", 0, "Agreed"]])
    assert.deepEqual(saved, [21])

    const {Participants} = env.load("@connect_telnyx/components/phone/phone/participants")
    const performed = []
    env.services.dialog.add(Participants, {perform: async (...args) => {
        performed.push(args)
        return args[0] === "participants" ? env.local({canInvite: true, participants: [
            {key: "host", status: "connected"}, {key: "g1", suffix: "44", status: "connected"}]}) : true
    }})
    await flush(10)
    assert.match(env.texts(".modal ul")[0], /You · Host.*Guest · •••• 44/)
    await env.click(".modal li button", "Mute")
    await env.type("#tnx_guest_phone", "+12025550155")
    await env.click(".modal button", "Invite")
    await env.click(".modal .alert button", "Call guest")
    assert.deepEqual(performed.filter(([name]) => name !== "participants"), [["mute", "g1", true], ["invite", "+12025550155"]])
    await env.click(".modal footer button", "Close")
    assert.equal(env.$(".modal"), null)
    assert.deepEqual(env.errors, [])
})

test("changing the account verifies, warns and cannot be closed while busy", mounted, async () => {
    const preview = {current: "Old", target: "New", switching: true, numbers: [], missing: [], recordings: 0, voicemails: 0,
        erase: {number: 1, domain: 1, exten: 2, callflow: 3, ai_assistant: 0, "ai.messaging": 0, knowledge_article: 0, "ai.test": 0},
        plan: {database: "demo", url: "https://odoo.example.com", services: [], rows: [], domains: [], assistants: []}}
    let finish
    const env = page({telnyx_change_account: (key, publicKey, seen) => seen
        ? new Promise(resolve => { finish = () => resolve({warnings: ["Check webhooks"]}) }) : preview})
    env.load("@connect_telnyx/account_change/account_change")
    env.load("@web/core/registry").registry.category("actions").get("connect_telnyx.change_account")({services: env.services})
    await flush()
    assert.equal(env.texts(".modal h4")[0], "Change Telnyx Account")
    assert.ok(env.$("footer .btn-primary").disabled)
    await env.type("#telnyx_candidate_key", "key")
    await env.type("#telnyx_candidate_public", "public")
    await env.click("footer button", "Test Connection")
    assert.match(env.texts(".modal main")[0], /permanently erases.*1 numbers/)
    assert.ok(env.$("footer .btn-primary").disabled)
    await env.type("#telnyx_confirm_erase", true)
    await env.click("footer button", "Switch and Sync")
    await env.click(".modal .close")
    assert.ok(env.$(".modal"), "a running change stays on screen")
    finish()
    await flush()
    assert.match(env.texts(".modal main")[0], /account updated.*Check webhooks/)
    await env.click("footer button", "Done")
    assert.equal(env.actions.at(-1).tag, "reload")
    assert.deepEqual(env.errors, [])
})

// -------------------------------------------------------------- the screens

test("the agenda keeps notes with their activity", mounted, async () => {
    const row = (id, title, call = false) => ({id, title, document: "Order " + id, model: "sale.order", res_id: id, date: "2026-01-0" + id,
        period: "today", number: "+1202555014" + id, revision: "r" + id, can_follow: true, can_create_task: Boolean(call), call})
    let rows = [row(1, "First", {id: 5, status: "completed", duration: "1:00", summary: "From call"}), row(2, "Second")]
    const env = page({telnyx_agenda: () => ({rows, counts: {all: rows.length}, today: "2026-01-01", methods: [{id: "client", name: "Web"}]}),
        telnyx_agenda_task: {model: "project.task", context: {}}})
    const {CallAgenda} = env.load("@connect_telnyx/components/agenda/agenda")
    const agenda = await env.mount(CallAgenda, {action: {}, actionId: 1})
    assert.equal(env.$("#tnx_activity_result").value, "From call")
    await env.type("#tnx_activity_result", "My notes")
    await env.type("#tnx_followup", true, "change")
    await env.type("[aria-label='Follow-up title']", "Call back")
    await env.click(".o_tnx_plan", "Second")
    assert.equal(env.$("#tnx_activity_result").value, "")
    await env.type("#tnx_activity_result", "Other notes")
    await env.click(".o_tnx_plan", "First")
    assert.equal(env.$("#tnx_activity_result").value, "My notes")
    // The contact changed: the notes belong to someone else, so a new draft starts.
    rows = [{...rows[0], partner_id: 77}, rows[1]]
    await env.click("header button", "Refresh")
    assert.equal(env.$("#tnx_activity_result").value, "From call")
    await env.type("#tnx_activity_result", "New notes")
    await env.type("#tnx_due_date", "2026-02-01")
    assert.equal(agenda.draft.result, "New notes")
    assert.equal(agenda.draft.date, "2026-02-01")
    await env.click("article button", "Reschedule")
    assert.deepEqual(env.called("telnyx_agenda_reschedule"), [[1, "r1", "2026-02-01"]])
    await env.click("article button", "New task")
    assert.equal(env.window.legacy[0].resModel, "project.task")
    env.window.legacy[0].onRecordSaved({resId: 8})
    await flush()
    await env.click("article button", "Open task")
    assert.equal(env.actions.at(-1).res_id, 8)
    env.$("article form").dispatchEvent(new env.window.Event("submit", {bubbles: true, cancelable: true}))
    await flush()
    assert.equal(env.called("telnyx_agenda_finish")[0][2], "New notes")
    agenda.destroy()
    assert.deepEqual(env.errors, [])
})

test("assistant chats are taken over, answered and assigned", mounted, async () => {
    const row = {id: 3, customer: "+12025550144", sender: "+12025550100", channel: "WhatsApp", updated: "2026-01-01T10:00:00Z", mode: "ai", revision: 1}
    let mode = "ai"
    const chat = () => ({...row, mode, messages: [{role: "user", text: "Hello <b>"}]})
    const env = page({list_assistant_chats: () => [{...row, mode}], read_assistant_chat: chat,
        set_assistant_chat_mode: (ids, id, revision, target) => { mode = target; return {...row, mode} },
        reply_assistant_chat: {status: "sent"}, assign_assistant_chat: true})
    const {AssistantChats} = env.load("@connect_telnyx/components/chat/chats")
    await env.mount(AssistantChats, {action: {params: env.local({profile: 8, name: "Support", operatorDomain: [["id", ">", 0]]})}, actionId: 1})
    assert.equal(env.actions[0].url.profile, 8)
    assert.equal(env.texts("h1")[0], "Support")
    await env.click(".o_tnx_chat_card")
    assert.equal(env.texts(".o_tnx_turn p")[0], "Hello <b>")
    await env.click("button", "Assign chat")
    env.window.legacy[0].onSelected([5])
    await flush()
    assert.equal(env.called("assign_assistant_chat")[0][3], 5)
    await env.click("button", "Take over chat")
    await env.type("#tnx_operator_reply", "Hi")
    await env.click("button", "Send reply")
    assert.equal(env.called("reply_assistant_chat")[0][3], "Hi")
    assert.equal(env.$("#tnx_operator_reply").value, "")
    assert.deepEqual(env.errors, [])
})

test("queues, dispatch and supervision accept their commands", mounted, async () => {
    const queue = {id: 1, name: "Sales", number: "800", state: "ready", revision: 4, waiting: 2, capacity: 9, codes: true}
    const board = {configured: true, employees: [{key: "k", name: "Bob", route: "Sales"}]}
    const env = page({my_queues: {queues: [queue], devices: {client: "online"}}, set_my_queue_status: {},
        dispatch_board: {interval: 5, rows: [{id: 6, index: 1, caller: "+12025550144", wait: 65, remaining: 30, state: "waiting", agents: [{id: 2, name: "Bob"}]}]},
        supervision_board: () => board})
    const queues = await env.mount(env.load("@connect_telnyx/components/queues/queues").MyQueues, {action: {}, actionId: 1})
    assert.match(env.texts(".o_tnx_queue")[0], /Sales.*Signed in.*2 \/ 9.*\*71\*800/)
    await env.click("button", "Pause")
    await env.type("[aria-label='Pause reason']", "Lunch")
    env.$(".o_tnx_queue form").dispatchEvent(new env.window.Event("submit", {bubbles: true, cancelable: true}))
    await flush()
    assert.deepEqual(env.called("set_my_queue_status"), [[1, "paused", 4, "Lunch"]])
    queues.destroy()
    const dispatch = await env.mount(env.load("@connect_telnyx/components/queues/dispatch").DispatchBoard,
        {action: {name: "Sales", params: {queue_id: 1}}, actionId: 1})
    assert.match(env.texts("article")[0], /\+12025550144.*waiting/)
    await env.type("[aria-label='Available agent']", "2", "change")
    await env.click("button", "Offer call")
    assert.deepEqual(env.called("offer_waiting_call"), [[[1], 6, 1, 2]])
    dispatch.destroy()
    const supervision = await env.mount(env.load("@connect_telnyx/components/queues/supervision").Supervision, {action: {}, actionId: 1})
    await env.click("button", "Coach")
    assert.deepEqual(env.called("request_supervision"), [["k", "whisper"]])
    board.current = {id: 3, employee: "Bob", route: "Sales", mode: "whisper", state: "active"}
    env.notify("connect_telnyx.supervision")
    await flush()
    await env.click("button", "Stop")
    assert.deepEqual(env.called("stop_supervision"), [[3]])
    supervision.destroy()
    assert.deepEqual(env.errors, [])
})

test("the number catalog, the route review and the order comments work", mounted, async () => {
    const offer = {phone: "+12025550144", region: "NY", features: ["voice"], upfront: 1, monthly: 2, currency: "USD", reservable: true}
    const env = page({
        telnyx_catalog_info: country => ({country: country || "US", company: "Demo", balance: {amount: 5, currency: "USD"}, enabled: false,
            countries: [{code: "US", name: "United States"}, {code: "DE", name: "Germany"}], types: [["local", "Local"], ["national", "National"]],
            coverage: {local: ["voice"]}}),
        telnyx_catalog_search: [offer], create_cart: {type: "ir.actions.act_window"},
        telnyx_review_sync: {binding: "ready", database: "demo", url: "https://odoo.example.com", account: "a", when: 1, signature: "s", domains: [], assistants: [],
            services: [{name: "App", before: "", after: "https://x"}], rows: [{phone: "+12025550144", action: "Update", before: "a", after: "b"}]},
        carrier_comments: {reference: "R1", signature: "s", when: 1, rows: [{id: 1, carrier: true, time: "now", body: "Hi"}]}, send_carrier_reply: true,
    })
    const catalog = await env.mount(env.load("@connect_telnyx/components/inventory/catalog").NumberCatalog, {action: {}, actionId: 1})
    await env.type("[aria-label='Starts with']", "202")
    env.$("form").dispatchEvent(new env.window.Event("submit", {bubbles: true, cancelable: true}))
    await flush()
    assert.equal(env.called("telnyx_catalog_search")[0][2], "202")
    await env.click("tbody button", "Add")
    assert.match(env.texts("aside")[0], /1 \/ 10.*2\.00 USD/)
    await env.click("button", "Review quote")
    assert.deepEqual(env.called("create_cart"), [["US", "local", ["+12025550144"]]])
    await env.type("[aria-label=Country]", "DE", "change")
    assert.match(env.texts("aside")[0], /0 \/ 10/)
    catalog.destroy()
    const review = await env.mount(env.load("@connect_telnyx/components/inventory/review").TelnyxSyncReview, {action: {}, actionId: 1})
    assert.match(env.texts("tbody").join(" "), /App.*—.*https:\/\/x.*\+12025550144Update/)
    await env.click("button", "Apply sync")
    await env.click("footer button", "Apply changes")
    assert.deepEqual(env.called("telnyx_confirm_sync"), [[1, "s", "apply"]])
    review.destroy()
    await env.mount(env.load("@connect_telnyx/components/inventory/order_comments").OrderComments, {action: {params: {orderId: 4}}, actionId: 1})
    await env.type("#tnx_order_reply", "Thanks")
    await env.click("button", "Review reply")
    assert.match(env.$(".modal p").textContent, /information\.\n\nThanks/)
    await env.click("footer button", "Send to Telnyx")
    assert.deepEqual(env.called("send_carrier_reply"), [[[4], "s", 1, "Thanks"]])
    assert.deepEqual(env.errors, [])
})

test("the flow designer edits, previews and saves a graph", mounted, async () => {
    const {newNode} = await import("../static/src/components/flow/layout.js")
    const graph = [
        {...newNode("start", "start"), exits: {next: "menu"}},
        {...newNode("menu", "menu"), exits: {"key:1": "ask"}},
        {...newNode("ai_gather", "ask"), exits: {collected: "queue"},
            answers: [{name: "order", type: "string", description: "Order"}, {name: "vip", type: "boolean", description: "VIP"}]},
        {...newNode("queue", "queue"), exits: {}},
    ]
    const state = {name: "Main", graph, layout: {}, labels: {}, versions: [{id: 1, number: 1, date: "today"}], active: 1, selected: 1,
        editable: true, draft: true, revision: 2, models: {queue: "connect.telnyx.queue", menu: "connect.telnyx.sound"}}
    const env = page({designer_state: state, designer_save: (ids, saved, layout) => ({...state, graph: saved, layout}),
        designer_preview: {issues: [], path: [{node: "start", port: "next"}, {node: "menu"}]}, "read connect.telnyx.queue": [{display_name: "Support"}]})
    env.window.requestAnimationFrame = callback => setTimeout(callback, 0)
    const designer = await env.mount(env.load("@connect_telnyx/components/flow/designer").FlowDesigner,
        {action: {params: {flow_id: 5}}, actionId: 1})
    assert.equal(env.texts(".tnx_card").length, 4)
    assert.equal(env.window.document.querySelectorAll(".tnx_edges > path").length, 3)
    await env.click("[data-node=menu] .tnx_card_head")
    await env.type("#tnxPrompt", "Welcome")
    assert.equal(designer.current.prompt, "Welcome")
    await env.type("[aria-label=Key]", "2", "change")
    assert.deepEqual(Object.keys(designer.current.exits), ["key:2"])
    await env.click("[data-node=queue] .tnx_card_head")
    await env.click(".tnx_inspector button", "Choose")
    env.window.legacy[0].onSelected([9])
    await flush()
    assert.match(env.texts(".tnx_resource")[0], /Support/)
    await env.click("[data-add=hangup]")
    assert.equal(env.texts(".tnx_card").length, 5)
    await env.click("[aria-label=Undo]")
    assert.equal(env.texts(".tnx_card").length, 4)
    await env.click("header button", "Preview")
    const sample = "#test_ask_0", yes = "#test_ask_1", queue = "#test_queue"
    await env.type(sample, "A1")
    await env.type(yes, "true", "change")
    await env.type(queue, "overflow", "change")
    await env.type("#test_menu", "2")
    await env.click("button", "Trace path")
    assert.deepEqual(env.called("designer_preview").at(-1)[3], {menu: "2", ask: '{"order":"A1","vip":true}', queue: "overflow"})
    assert.equal(env.texts(".tnx_path li").length, 2)
    // Clear samples replaces the objects behind these fields.
    await env.click("button", "Clear samples")
    assert.equal(env.$(sample).value, "")
    await env.type(sample, "B2")
    await env.click("button", "Trace path")
    assert.deepEqual(env.called("designer_preview").at(-1)[3], {menu: "", ask: '{"order":"B2"}', queue: "timeout"})
    let left = false
    const leave = () => env.window.leave().then(() => { left = true })
    leave()
    await flush()
    await env.click(".modal .close")
    assert.equal(left, false, "Odoo 15 leaves the page as soon as the answer arrives")
    leave()
    await flush()
    await env.click("footer button", "Leave")
    assert.equal(left, true)
    await env.click("button", "Save draft")
    assert.equal(env.called("designer_save").length, 1)
    assert.equal(designer.state.dirty, false)
    assert.deepEqual(env.errors, [])
})

test("the queue report and the phone invitation render", mounted, async () => {
    const env = page({"read connect.telnyx.device": [{state: "invited"}]})
    env.load("@connect_telnyx/components/dashboard/dashboard")
    const {component} = env.load("@web/core/registry").registry.category("connect.call_dashboard").get("telnyx")
    const opened = []
    const numbers = {total: 3, answered: 2, callback: 0, lost: 1, ended: 1, timeout: 0, overflow: 0, open: 0, average: 12}
    await env.mount(component, {open: (domain, name) => opened.push(name), report: env.local({aggregate_only: false, extra: {previous: numbers,
        queues: {summary: numbers, rows: [{id: 1, name: "Sales", ...numbers, finished: 1, longest: 30, filter: [["telnyx_queue_id", "=", 1]]}]}}})})
    await env.click("tbody button")
    assert.deepEqual(opened, ["Sales"])
    // A report without queues still needs a root node.
    await env.mount(component, {open() {}, report: env.local({extra: {}})})
    env.load("@connect_telnyx/widgets/device/device_qr")
    const {DateTime} = {DateTime: Date}
    await env.mount(env.window.telnyx_device_qr, {name: "qr", readonly: true, record: {resId: 4, load() {}, data: {
        state: "invited", qr: "QUJD", expires_at: new DateTime(Date.now() + 60000)}}})
    assert.match(env.texts("section[aria-label='Connect a phone']")[0], /Set up Linphone.*Seconds left (?:59|60)/)
    assert.deepEqual(env.errors, [])
})

test("the website widget opens, starts and ends a call", mounted, async () => {
    const env = page()
    const {CallWidget} = env.load("@connect_telnyx_website/widget/call_widget")
    // Without a published number the page still renders.
    await env.mount(CallWidget)
    assert.equal(env.$(".o_tnx_call"), null)
    const config = env.window.document.createElement("div")
    config.id = "o_telnyx_website_call"
    Object.assign(config.dataset, {team: "Sales", number: "+12025550144", color: "#112233", position: "left"})
    env.window.document.body.append(config)
    const widget = await env.mount(CallWidget, {inline: false})
    assert.ok(env.$(".o_tnx_call").classList.contains("is-left"))
    await env.click(".o_tnx_launcher")
    assert.match(env.texts(".o_tnx_panel")[0], /Sales.*Start call.*Dial by phone.*\+12025550144/)
    widget.phone = {call: {sent: [], dtmf(key) { this.sent.push(key) }}, mute() {}, stop() { widget.state.phase = "ended" }}
    widget.state.phase = "active"
    await flush()
    await env.click(".o_tnx_action", "Keypad")
    await env.click(".o_tnx_pad button", "5")
    assert.deepEqual(widget.phone.call.sent, ["5"])
    await env.click(".o_tnx_action", "End call")
    assert.match(env.texts(".o_tnx_panel")[0], /Call ended.*Call again/)
    assert.deepEqual(env.errors, [])
})

test("the website loads its template and survives a failed load", mounted, async () => {
    for (const broken of [false, true]) {
        const env = page({}, [])
        const requests = []
        env.window.fetch = async url => {
            requests.push(url)
            if (broken) throw new Error("offline")
            return {text: async () => read(url.slice(1))}
        }
        env.load("@connect_telnyx_website/widget/call_widget")
        const widget = env.load("web.public.widget").default.registry.ConnectCallWidget
        const el = env.window.document.createElement("div")
        el.setAttribute("props", '{"inline": true, "desk": true}')
        env.window.document.body.append(el)
        const config = env.window.document.createElement("div")
        config.id = "o_telnyx_website_call"
        env.window.document.body.append(config)
        await Object.assign(Object.create(widget), {el, _super: async () => {}}).start()
        assert.equal(requests.length, 1)
        assert.equal(env.window.document.querySelectorAll("#desk-pin").length, broken ? 0 : 1)
        assert.equal(env.errors.length, broken ? 1 : 0)
    }
})

test("the phone registers once when Odoo starts its service twice", mounted, async () => {
    const env = page({telnyx_phone_context: {scope: "one"}})
    const {phoneService} = env.load("@connect_telnyx/js/main")
    await Promise.all([phoneService.start({}, env.services), phoneService.start({}, env.services)])
    assert.equal(env.called("telnyx_phone_context").length, 1)
    const {registry} = env.load("@web/core/registry")
    assert.ok(registry.category("main_components").get("connectTelnyxPhone"))
    assert.ok(registry.category("systray").get("connectTelnyxPhoneSysTray"))
})

test("the phone field replaces the one of Odoo", () => {
    // Without this import Odoo registers its own phone field after this one.
    assert.match(read("connect_telnyx/static/src/widgets/phone_field/legacy.js"), /^import "web\._field_registry"$/m)
})
