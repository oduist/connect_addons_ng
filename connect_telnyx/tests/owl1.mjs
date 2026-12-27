// A page with the OWL release of Odoo 15, the templates and the real Telnyx
// components. The mounted tests need OWL and jsdom on NODE_PATH:
//   npm install --prefix /tmp/owl1 @odoo/owl@1.4.11 jsdom
import assert from "node:assert/strict"
import {readFileSync, readdirSync} from "node:fs"
import {createRequire} from "node:module"
import {dirname, join, normalize} from "node:path"
import {after} from "node:test"
import {fileURLToPath} from "node:url"

const REPO = fileURLToPath(new URL("../../", import.meta.url))
const require = createRequire(import.meta.url)
export const read = path => readFileSync(join(REPO, path), "utf8")

/** Files that the manifest of a module loads, such as ".js" of web.assets_backend. */
export function assets(module, extension) {
    const paths = [...read(module + "/__manifest__.py").matchAll(/'\/?(connect\w*\/static\/src\/[^']+)'/g)]
        .map(match => match[1]).filter(path => path.endsWith(extension))
    return [...new Set(paths.flatMap(path => {
        if (!path.includes("*")) return [path]
        const pattern = new RegExp("^" + path.replaceAll(".", "\\.").replaceAll("**", "\0")
            .replaceAll("*", "[^/]*").replaceAll("\0", ".*") + "$")
        const base = path.slice(0, path.indexOf("*"))
        return readdirSync(join(REPO, base), {recursive: true}).map(file => base + file)
            .filter(file => pattern.test(file))
    }))]
}

let JSDOM, owlPath
try {
    ({JSDOM} = require("jsdom"))
    owlPath = require.resolve("@odoo/owl").replace(/[^/]+$/, "owl.iife.js")
} catch {
    // The mounted tests are skipped.
}
export const mounted = {skip: owlPath ? false : "install @odoo/owl@1.4.11 and jsdom, then set NODE_PATH"}

// The timers of an open page keep the process alive.
const windows = []
after(() => { for (const window of windows) window.close() })

export const flush = async (rounds = 6) => {
    for (let i = 0; i < rounds; i++) await new Promise(resolve => setTimeout(resolve, 5))
}

// The parts of the Odoo 15 web client that these components import. They keep
// the names, the limits and the prop checks of the original modules.
const WEB = `
const {Component, hooks, tags} = owl
const store = {}
const registry = {category: name => store[name] ||= new (class {
    entries = {}
    add(key, value) {
        if (key in this.entries) throw new Error(key + " already exists")
        this.entries[key] = value
        return this
    }
    get(key, value) { return this.entries[key] ?? value }
})()}
function useService(name) {
    const {services} = Component.current.env
    if (!(name in services)) throw new Error("Service " + name + " is not available")
    return services[name]
}
function onDestroyed(callback) {
    const component = Component.current
    const destroy = component.__destroy
    component.__destroy = (...args) => { destroy.call(component, ...args); callback() }
}
function useEffect(effect, computeDependencies = () => [NaN]) {
    let cleanup, dependencies, reapply = false
    hooks.onMounted(() => { dependencies = computeDependencies(); cleanup = effect(...dependencies) || (() => {}) })
    hooks.onWillPatch(() => {
        const next = computeDependencies()
        reapply = next.some((value, i) => value !== dependencies[i])
        if (reapply) { cleanup(); dependencies = next }
    })
    hooks.onPatched(() => { if (reapply) cleanup = effect(...dependencies) || (() => {}) })
    hooks.onWillUnmount(() => cleanup())
}
class Dialog extends Component {
    setup() {
        if (this.constructor === Dialog) throw new Error("Dialog should not be used by itself")
        this.close = this.close.bind(this)
        for (const name of ["contentClass", "fullscreen", "renderFooter", "renderHeader", "size", "technical", "title"]) {
            this[name] = this.constructor[name]
        }
    }
    close() { this.props.close() }
}
Object.assign(Dialog, {renderFooter: true, renderHeader: true, size: "modal-lg", title: "Odoo",
    bodyTemplate: tags.xml\`<div/>\`, footerTemplate: tags.xml\`<button t-on-click="close">Ok</button>\`})
Dialog.template = tags.xml\`
    <div class="modal" t-att-class="size">
        <header t-if="renderHeader"><h4 t-esc="title"/><button class="close" t-on-click="close">x</button></header>
        <main><t t-call="{{ constructor.bodyTemplate }}"/></main>
        <footer t-if="renderFooter"><t t-call="{{ constructor.footerTemplate }}"/></footer>
    </div>\`
const _t = text => text
const date = {deserializeDate: value => value, deserializeDateTime: value => value,
    formatDate: value => value, formatDateTime: value => value}
return {
    "@web/core/registry": {registry}, "@web/core/dialog/dialog": {Dialog}, "@web/core/l10n/dates": date,
    "@web/core/utils/hooks": {useService, useEffect, onDestroyed},
    "@web/core/l10n/translation": {_t}, "@web/session": {session: {db: "demo"}},
    "@web/core/utils/strings": {sprintf: (text, ...values) => text.replace(/%s/g, () => values.shift())},
    "@web/core/utils/timing": {debounce: callback => callback},
    "@web/core/assets": {loadAssets: async () => {}},
    "@web/webclient/actions/action_hook": {useSetupAction: options => { window.leave = options.beforeLeave }},
    "@connect/utils/client": {user: {userId: 7}, webClient: {services: {}}},
    "@connect/utils/dialogs": {
        openFormDialog: options => window.legacy.push({form: true, ...options}),
        openSelectDialog: options => window.legacy.push(options)},
    "@connect/utils/fields": {standardFieldProps: {name: String, record: Object, readonly: Boolean}, registerField: (name, {component}) => { window[name] = component }},
    "web.public.widget": {default: {registry: {}, Widget: {extend: value => value}}},
}`

/** Run a module of the assets in the page, in the way of the Odoo bundler. */
function loader(window) {
    const modules = window.eval(`(() => {${WEB}})()`)
    const load = name => {
        if (modules[name]) return modules[name]
        const [, module, rest] = name.match(/^@(connect\w*)\/(.*)$/) || assert.fail("Not available on Odoo 15: " + name)
        const path = `${module}/static/src/${rest}.js`
        const exports = []
        const header = []
        const source = read(path)
            .replace(/^import (.+?) from ["'](.+?)["'];?$/gm, (line, names, from) => {
                const target = from.startsWith(".") ? "@" + normalize(join(dirname(name.slice(1)), from)) : from
                const pick = names.startsWith("{") ? names.replace(/ as /g, ": ") : `{default: ${names}}`
                header.push(`const ${pick} = load(${JSON.stringify(target)});`)
                return ""
            })
            .replace(/^export default .*$/gm, "")
            .replace(/^export ((?:async )?(?:class|function|const) )(\w+)/gm, (line, kind, exported) => {
                exports.push(exported)
                return kind + exported
            })
        window.load = load
        modules[name] = window.eval(`(() => {const load = window.load;${header.join("")}\n${source}\nreturn {${exports}}})()\n//# sourceURL=${path}`)
        return modules[name]
    }
    return load
}

/** Open a page. Each answer replaces the reply of one server method. */
export function page(answers = {}, templates = ["connect", "connect_telnyx", "connect_telnyx_website"]) {
    const {window} = new JSDOM("<body></body>", {
        runScripts: "outside-only", pretendToBeVisual: true, url: "https://odoo.example.com/web"})
    windows.push(window)
    window.eval(readFileSync(owlPath, "utf8") + "\nwindow.owl = owl")
    const {owl, document} = window
    // OWL checks props only in this mode, as Odoo does with debug=1.
    owl.config.mode = "dev"
    owl.config.enableTransitions = false
    // The event classes of jsdom belong to another realm than the page.
    Object.defineProperty(window.Object, Symbol.hasInstance, {
        value: value => value !== null && ["object", "function"].includes(typeof value)})
    // OWL recognizes only arrays of its own page.
    const local = value => value === undefined ? value : window.JSON.parse(JSON.stringify(value))
    const calls = [], actions = [], notices = [], dialogs = [], errors = []
    const reply = async (method, args) => {
        calls.push([method, ...JSON.parse(JSON.stringify(args))])
        const answer = answers[method]
        return local(typeof answer === "function" ? await answer(...args) : method in answers ? answer : {})
    }
    const orm = {
        call: (model, method, args = []) => reply(method, args),
        read: (model, ...args) => reply("read " + model, args),
        searchRead: async (model, ...args) => { const rows = await reply("read " + model, args); return Array.isArray(rows) ? rows : local([]) },
        search: async (model, ...args) => { const rows = await reply("search " + model, args); return Array.isArray(rows) ? rows : local([]) },
        create: (model, ...args) => reply("create " + model, args), unlink: (model, ...args) => reply("unlink " + model, args),
    }
    orm.silent = orm
    const bus = {listeners: {}, addChannel() {},
        subscribe(name, callback) { (this.listeners[name] ||= new Set()).add(callback) },
        unsubscribe(name, callback) { this.listeners[name]?.delete(callback) }}
    const services = {
        orm, "connect.bus": bus, router: {pushState: state => actions.push({url: state}), current: {hash: {}}},
        action: {doAction: (action, options) => { actions.push(action); return options?.onClose?.() }, restore: () => actions.push("restore")},
        notification: {add(message, options) { notices.push(message); return () => options?.onClose?.() }},
        menu: {getAll: () => [], selectMenu() {}},
    }
    const qweb = new owl.QWeb()
    owl.Component.env = {qweb, services}
    window.legacy = []
    Object.assign(window.HTMLMediaElement.prototype, {play: async () => {}, pause() {}})
    window.HTMLElement.prototype.showModal = window.HTMLElement.prototype.close = () => {}
    window.matchMedia = () => ({matches: false})
    window.Element.prototype.scrollIntoView = window.Element.prototype.scrollTo = () => {}
    window.console = {...console, log() {}, error: (...args) => errors.push(args.join(" ")), warn() {}}
    window.addEventListener("error", event => errors.push(String(event.error)))
    const load = loader(window)
    services.dialog = {add(Component, props, options = {}) {
        const {Dialog} = load("@web/core/dialog/dialog")
        assert.ok(Component.prototype instanceof Dialog, Component.name + " must be a subclass of Dialog")
        const entry = {name: Component.name}
        const close = () => {
            if (entry.closed) return
            entry.closed = true
            options.onClose?.()
            entry.component?.destroy()
        }
        dialogs.push(entry)
        owl.mount(Component, {target: document.body, props: Object.assign(new window.Object(), props, {close})}).then(component => {
            entry.component = component
            if (entry.closed) component.destroy()
        }, error => errors.push(String(error)))
        return close
    }}
    const names = {}
    for (const module of templates) {
        for (const path of assets(module, ".xml")) {
            // The form extensions of Odoo itself are not OWL components.
            const doc = new window.DOMParser().parseFromString(read(path), "text/xml")
            for (const node of doc.documentElement.children) {
                if (node.getAttribute("owl") !== "1") continue
                const name = node.getAttribute("t-name")
                node.removeAttribute("owl")
                qweb.addTemplate(name, node.outerHTML)
                names[name] = path
            }
        }
    }
    const $ = selector => document.querySelector(selector)
    const texts = selector => [...document.querySelectorAll(selector)]
        .map(node => node.textContent.replace(/\s+/g, " ").trim())
    return {
        window, owl, qweb, names, calls, actions, notices, dialogs, errors, services, answers, $, texts, load, local, bus,
        called: method => calls.filter(([name]) => name === method).map(([, ...args]) => args),
        notify: name => { for (const callback of bus.listeners[name] || []) callback(local({})) },
        mount: async (Component, props = {}) => {
            const component = await owl.mount(Component, {
                target: document.body, props: Object.assign(new window.Object(), props)})
            await flush()
            return component
        },
        async click(selector, text) {
            const nodes = [...document.querySelectorAll(selector)]
            const node = text ? nodes.find(item => item.textContent.includes(text)) : nodes[0]
            assert.ok(node, `${selector} ${text || ""}`)
            assert.ok(!node.disabled, `${selector} ${text || ""} is disabled`)
            node.click()
            await flush()
        },
        async type(selector, value, event = "input") {
            const node = $(selector)
            assert.ok(node, selector)
            if (node.type === "checkbox") node.checked = value
            else node.value = value
            node.dispatchEvent(new window.InputEvent(event, {data: value, bubbles: true}))
            await flush()
        },
    }
}
