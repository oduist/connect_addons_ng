// Odoo 15 ships OWL 1.4.11. Mount the web phone of this module with it:
//   npm install --prefix /tmp/owl1 @odoo/owl@1.4.11 jsdom
//   NODE_PATH=/tmp/owl1/node_modules node --test connect_infobip/tests/*.test.mjs
import test from "node:test"
import assert from "node:assert/strict"
import {readdirSync, readFileSync} from "node:fs"
import {createRequire} from "node:module"

const root = new URL("../static/src/", import.meta.url)
const source = (file) => readFileSync(new URL(file, root), "utf8")
const templates = readdirSync(new URL("components/", root), {recursive: true})
    .filter((file) => file.endsWith(".xml")).map((file) => source("components/" + file))
const flush = () => new Promise((resolve) => setTimeout(resolve, 50))

test("templates use only what OWL 1 supports", () => {
    assert.equal(templates.length, 4)
    for (const xml of templates) assert.doesNotMatch(xml, /\st-out=|\st-portal=|\s[\w-]+\.bind=/)
})

test("the web phone renders and reacts to clicks in OWL 1.4.11", async (t) => {
    const require = createRequire(import.meta.url)
    let JSDOM, owlPath
    try {
        ({JSDOM} = require("jsdom"))
        owlPath = require.resolve("@odoo/owl").replace(/[^/]+$/, "owl.iife.js")
    } catch {
        return t.skip("install @odoo/owl@1.4.11 and jsdom, then set NODE_PATH")
    }
    const {window} = new JSDOM("<body/>", {
        runScripts: "outside-only", pretendToBeVisual: true, url: "https://example.com/web"})
    t.after(() => window.close())
    window.eval(readFileSync(owlPath, "utf8") + "\nwindow.owl = owl")
    assert.equal(window.owl.__info__.version, "1.4.11")
    window.BroadcastChannel = class { postMessage() {} }
    const favorite = {id: 1, name: "Ann", partner: false, user: false, phone_number: "+12025550101"}
    const colleague = {id: 2, name: "Bob", exten_number: "102", user_id: 5}
    const contact = {id: 3, name: "Cleo", phone_sanitized: "+12025550103"}
    // OWL recognizes only the arrays of its own window.
    const records = (record) => window.JSON.parse(JSON.stringify([record]))
    const calls = []
    const added = {}
    const services = {
        orm: {
            searchRead: async (model) => records(model === "connect.favorite" ? favorite : contact),
            call: async (model, method) => {
                if (method === "get_infobip_client_token") return {token: "t", calls_config_id: "cfg"}
                if (method === "search_directory") return records(colleague)
                return method === "api_get_partner" && {id: false}
            },
        },
        action: {doAction: (action) => calls.push(action)}, notification: {add() {}},
    }
    Object.assign(window, {
        useService: (name) => services[name], user: {userId: 7}, loadAssets: async () => {},
        useDebounced: (callback) => callback, _t: (text) => text,
        registry: {category: () => ({add: (name, value) => { added[name] = value }})},
    })
    const load = (file, names) => window.eval(`Object.assign(window, (() => {
        ${source(file).replace(/^import .*$/gm, "").replace(/^export /gm, "")}
        return {${names}}
    })())`)
    window.eval(`
        window.ConnectEventBus = window.EventBus = class extends EventTarget {
            trigger(name, detail) { this.dispatchEvent(new CustomEvent(name, {detail})) }
        }
        window.Calls = class extends owl.Component {}
        Calls.template = owl.tags.xml\`<div/>\`
        window.ConnectBrand = class extends owl.Component {}
        ConnectBrand.template = owl.tags.xml\`<button class="brand" t-on-click="() => props.onNavigate()"/>\``)
    load("js/utils.js", "setFocus, dialTone, browser")
    load("components/phone/contacts/contacts.js", "Contacts")
    load("components/phone/favorites/favorites.js", "Favorites")
    load("components/phone/tray/tray.js", "PhoneSysTray")
    load("components/phone/phone/phone.js", "Phone")
    load("js/main.js", "phoneService")

    const qweb = new window.owl.QWeb()
    for (const xml of templates) qweb.addTemplates(xml.replace(/<\?xml[^>]*>/, ""))
    window.owl.Component.env = {qweb}
    const {document} = window
    const mount = ({Component, props}) => new Component(null, props).mount(document.body)

    assert.equal(window.phoneService.start({}, services), undefined)
    // Odoo mounts the main components before the token has arrived.
    await mount(added.connectInfobipPhone)
    await flush()
    const panel = document.querySelector(".o_root_connect_phone")
    assert.ok(panel.querySelector("#connect-infobip-remote-audio"))
    assert.ok(panel.classList.contains("o_hide"))

    await mount(added.connectInfobipPhoneSysTray)
    document.querySelector(".toggle-phone").click()
    await flush()
    assert.ok(!panel.classList.contains("o_hide"))

    const input = panel.querySelector("input[type=tel]")
    input.value = "o"
    input.dispatchEvent(new window.Event("input"))
    await flush()
    assert.match(panel.querySelector(".o_contact_table").textContent, /Bob\s*102\s*Cleo\s*\+12025550103/)
    panel.querySelector("td.o_contact_info + td button").closest("tr").nextElementSibling
        .querySelector("td.o_contact_info").click()
    assert.equal(calls[0].res_id, 3)

    const dialed = []
    added.connectInfobipPhoneSysTray.props.bus.addEventListener(
        "busPhoneMakeCall", ({detail}) => dialed.push(detail.phone))
    panel.querySelector("[title='Call to 102']").click()
    await flush()
    panel.querySelector("[title=Favorites]").click()
    await flush()
    assert.match(panel.querySelector(".o_favorites_list").textContent, /Ann/)
    panel.querySelector(".o_favorites_list tr").click()
    await flush()
    assert.deepEqual(dialed, ["102", "+12025550101"])

    panel.querySelector(".brand").click()
    await flush()
    assert.ok(panel.classList.contains("o_hide"))
})
