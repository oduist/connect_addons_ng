/** @odoo-module **/

const { Component } = owl;
const { onMounted } = owl.hooks;
const { onWillStart } = owl.hooks;
import {sprintf} from "@web/core/utils/strings"
import { useEffect } from "@web/core/utils/hooks";
const { useExternalListener } = owl.hooks;
const { useRef } = owl.hooks;
const { useState } = owl.hooks;
import { registry } from "@web/core/registry"
import { useService } from "@web/core/utils/hooks"
import { _t } from "@web/core/l10n/translation"
import { ConfirmationDialog } from "@connect_telnyx/js/dialogs"
import { openFormDialog, openSelectDialog } from "@connect/utils/dialogs"
import { useSetupAction } from "@web/webclient/actions/action_hook"
import { deserializeDateTime, formatDateTime } from "@web/core/l10n/dates"
import { arrange, connector, HEAD, newNode, ports, removeNode, ROW, WIDTH } from "./layout"
import { previewInputs, sampleKey } from "./preview"

const clone = value => JSON.parse(JSON.stringify(value))
const clamp = (n, min, max) => Math.min(Math.max(min, n), max)

export class FlowDesigner extends Component {
    static template = "connect_telnyx.FlowDesigner"
    // A reloaded client action has no name of its own.
    static displayName = _t("Flow Designer")

    setup() {
        this.orm = useService("orm")
        this.router = useService("router")
        this.action = useService("action")
        this.dialog = useService("dialog")
        this.notify = useService("notification")
        this.canvas = useRef("canvas")
        this.trace = useRef("trace")
        this.examples = useRef("examples")
        this.flowId = this.props.action.params.flow_id
        this.state = useState({
            graph: [], layout: {}, labels: {}, versions: [], models: {}, issues: [], path: [],
            selectedId: "start", zoom: 1, pending: false, dirty: false, history: false,
            link: null, preview: false, inputs: {}, samples: {}, raw: {}, at: "", checked: false, serial: 0,
            back: 0, forward: 0, palette: false, inspector: false, filter: "", notice: "",
        })
        this.types = {
            start: [_t("Start"), "play", "green"],
            schedule: [_t("Schedule"), "calendar", "blue"],
            sound: [_t("Sound"), "volume-up", "teal"],
            ai_gather: [_t("AI Gather"), "comments", "ochre"],
            menu: [_t("IVR menu"), "th", "blue"],
            employee: [_t("Employee"), "user", "purple"],
            contact: [_t("Contact"), "address-book", "purple"],
            extension: [_t("Extension"), "hashtag", "purple"],
            group: [_t("Ring group"), "users", "purple"],
            queue: [_t("Queue"), "headphones", "purple"],
            number: [_t("External number"), "phone", "purple"],
            mailbox: [_t("Mailbox"), "envelope", "teal"],
            texml: [_t("TeXML"), "code", "ochre"],
            ai: [_t("AI assistant"), "microphone", "ochre"],
            form: [_t("Form settings"), "sliders", "ochre"],
            hangup: [_t("Hang up"), "stop", "red"],
        }
        this.sections = [
            [_t("Routing"), ["schedule", "sound", "menu", "ai_gather"]],
            [_t("Destinations"), ["employee", "contact", "extension", "group", "queue", "number", "mailbox"]],
            [_t("Other"), ["texml", "ai", "form", "hangup"]],
        ]
        this.text = {
            next: _t("Next"), open: _t("Open"), closed: _t("Closed"), invalid: _t("Invalid input"),
            matched: _t("Match"), collected: _t("Collected"), incomplete: _t("Incomplete"),
            silence: _t("Silence"), timeout: _t("Timeout"), overflow: _t("Overflow"),
        }
        onWillStart(() => this.reload())
        onMounted(() => {
            // Odoo restores a reloaded client action from the URL hash only.
            this.router.pushState({flow_id: this.flowId})
            if (this.state.name) this.env.config?.setDisplayName?.(this.state.name)
            this.fit(false)
        })
        useEffect(() => {
            if (this.state.path.length) this.trace.el?.scrollIntoView({block: "start"})
        }, () => [this.state.path])
        useExternalListener(window, "pointermove", e => this.move(e))
        useExternalListener(window, "pointerup", () => this.finishDrag())
        useExternalListener(window, "pointercancel", () => this.finishDrag())
        useSetupAction({
            beforeLeave: async () => {
                if (this.state.dirty && !(await this.confirm(_t("Leave without saving this draft?"), _t("Leave")))) {
                    // Odoo 15 ignores a returned false. Only a pending answer keeps this page open.
                    await new Promise(() => {})
                }
            },
        })
        // The action hook of Odoo 15 has no beforeUnload.
        useExternalListener(window, "beforeunload", ev => {
            if (this.state.dirty) {
                ev.preventDefault()
                ev.returnValue = ""
            }
        })
    }

    get current() { return this.node(this.state.selectedId) || this.state.graph[0] }
    get editing() { return this.state.editable && !this.state.history }
    get visibleSections() {
        const query = this.state.filter.toLowerCase().trim()
        return this.sections.map(([name, types]) =>
            [name, types.filter(t => this.types[t][0].toLowerCase().includes(query))]
        ).filter(([, types]) => types.length)
    }
    get ver() { return this.state.versions.find(v => v.id === this.state.active) }
    get extent() {
        let w = 450, h = 300
        for (const n of this.state.graph) {
            const [x, y] = this.state.layout[n.id]
            w = Math.max(w, x + WIDTH + 50)
            h = Math.max(h, y + HEAD + this.outputs(n).length * ROW + 50)
        }
        return [w, h+60]
    }
    get links() {
        const result = []
        const obstacles = this.state.graph.map(n => {
            const [x,y] = this.state.layout[n.id]
            return {x, bottom: y + HEAD + ROW * this.outputs(n).length}
        })
        let lane = 0
        for (const node of this.state.graph) {
            this.outputs(node).forEach((port, i) => {
                const end = this.state.layout[node.exits[port]]
                if (!end) return
                const start = this.state.layout[node.id]
                const between = obstacles.filter(p => p.x > start[0]+WIDTH && p.x < end[0]-WIDTH)
                const via = between.length ? Math.max(...between.map(p => p.bottom)) + 26 + 14 * (lane++ % 5) : 0
                result.push({
                    id: node.id + ":" + i,
                    active: this.state.path.some(p => p.node === node.id && p.port === port),
                    selected: this.current.id === node.id || this.current.id === node.exits[port],
                    d: connector(start, end, i, via),
                })
            })
        }
        return result
    }

    node(id) { return this.state.graph.find(n => n.id === id) }
    outputs(node) { return ports(node, !this.state.editable) }
    portLabel(port) {
        return port.startsWith("key:") ? sprintf(_t("Press %s"), port.slice(4)) : this.text[port] || port
    }
    title(node) { return this.types[node.type][0] }
    subtitle(node) {
        if (this.state.labels[node.id]) return this.state.labels[node.id]
        if (["menu", "ai_gather"].includes(node.type) && node.prompt) return node.prompt
        if (node.type === "number" && node.number) return node.number
        if (node.type === "start") return this.state.name
        if (node.type === "form") return _t("Run existing settings")
        if (node.type === "hangup") return _t("End this call")
        if (!this.state.editable) return _t("Published")
        return _t("Choose a destination")
    }
    stepLabel(node) {
        const order = this.state.graph.findIndex(n => n.id === node.id) + 1
        return order + ". " + this.title(node)
    }
    display(node) {
        const description = this.state.labels[node.id] || (this.state.editable && node.prompt)
        const brief = description && description.length > 52 ? description.slice(0, 51) + "…" : description
        return this.stepLabel(node) + (brief ? " · " + brief : "")
    }
    sampleKey(node, field) { return sampleKey(node, field) }
    clearTrace() {
        if (this.state.path.length) this.state.path = []
    }
    editSamples() {
        this.examples.el?.scrollIntoView({block: "start"})
    }
    resetPreview() {
        const inputs = Object.fromEntries(this.state.graph.filter(n => n.type === "queue").map(n => [n.id, "timeout"]))
        Object.assign(this.state, {inputs, samples: {}, raw: {}, at: "", path: []})
    }
    versionLabel(v) {
        return "v" + v.number + " · " + formatDateTime(deserializeDateTime(v.date)) +
            (v.id === this.state.active ? " · " + _t("Live") : "") +
            (v.restored ? " · " + sprintf(_t("Restored from v%s"), v.restored) : "")
    }
    get frameStyle() {
        const [width, height] = this.extent
        return `width:${(width+220)*this.state.zoom}px;height:${(height+210)*this.state.zoom}px`
    }
    get worldStyle() {
        const [width, height] = this.extent
        return `width:${width+220}px;height:${height+210}px;transform:scale(${this.state.zoom})`
    }
    position(node) {
        const [x, y] = this.state.layout[node.id]
        return `left:${x}px;top:${y}px;width:${WIDTH}px`
    }

    rpc(method, ...args) {
        return this.orm.call("connect.telnyx.callflow", method, [[this.flowId], ...args])
    }
    async task(fn) {
        if (this.state.pending) return
        this.state.pending = true
        try {
            await fn()
        } catch (e) {
            this.notify.add(e.data?.message || e.message || _t("Could not save your changes."), {
                type: "danger", sticky: true,
            })
        } finally {
            this.state.pending = false
        }
    }
    confirm(body, label) {
        return new Promise(resolve => this.dialog.add(ConfirmationDialog, {
            title: label, body, confirmLabel: label, confirm: () => resolve(true),
            cancel: () => resolve(false), dismiss: () => resolve(false),
        }))
    }
    apply(data, history = false) {
        const old = this.state.selectedId
        Object.assign(this.state, {
            ...data, history, labels: data.labels || {}, layout: {...arrange(data.graph), ...data.layout},
            back: 0, forward: 0, dirty: false, issues: [], path: [], link: null, preview: false, checked: false, notice: "",
        })
        this.resetPreview()
        this.state.selectedId = this.node(old) ? old : "start"
        this.undoStack = []
        this.redoStack = []
    }
    selectVersion(e) {
        const id = Number(e.target.value) || false
        return this.task(() => this.reload(id))
    }
    async reload(id = false) {
        if (this.state.dirty && !(await this.confirm(_t("Discard unsaved changes and reload?"), _t("Reload")))) {
            this.state.serial++
            return
        }
        try {
            this.apply(await this.rpc("designer_state", id), Boolean(id))
        } catch (error) {
            // Restore the native select to the version still displayed on the canvas.
            this.state.serial++
            throw error
        }
        if (this.canvas.el) this.fit(false)
    }
    async save() {
        if (!this.editing) return
        await this.task(async () => {
            this.apply(await this.rpc("designer_save", this.state.graph, this.state.layout, this.state.revision))
            this.state.notice = _t("Draft saved. Live calls are unchanged.")
        })
    }
    async discard() {
        if (!this.editing || !(await this.confirm(_t("Discard the saved draft and all unsaved changes?"), _t("Discard draft")))) return
        await this.task(async () => {
            this.apply(await this.rpc("designer_discard", this.state.revision))
            this.fit(false)
        })
    }
    async publish() {
        if (!this.state.editable) return
        const rollback = this.state.history ? this.state.selected : false
        if (!rollback && (this.state.dirty || !this.state.draft)) return
        const body = rollback ?
            _t("Publish a new copy of this version for new calls? Your saved draft will be kept.") :
            _t("Use this draft for new calls? Calls already in a menu keep their current route. External calls can incur charges.")
        await this.task(async () => {
            if (!(await this.check()) || !(await this.confirm(body, rollback ? _t("Restore version") : _t("Publish")))) return
            this.apply(await this.rpc("designer_publish", this.state.revision, rollback))
            this.state.history = Boolean(rollback && this.state.draft)
            this.state.notice = sprintf(_t("Version %s is live."), this.ver.number)
        })
    }
    async check(preview = false) {
        const s = this.state
        const at = s.at ? new Date(s.at).toISOString().slice(0, 19).replace("T", " ") : false
        const result = await this.rpc("designer_preview", s.graph, s.layout, preview ? previewInputs(s) : {}, at)
        Object.assign(s, {issues: result.issues, path: preview ? result.path : [], checked: true, notice: ""})
        if (s.issues.length) {
            s.preview = false
            this.focus(s.issues[0].node)
            return false
        }
        return true
    }

    snapshot() {
        const {graph, layout, labels, selectedId} = this.state
        return clone({graph, layout, labels, selectedId})
    }
    change() {
        this.undoStack.push(this.snapshot())
        if (this.undoStack.length > 50) this.undoStack.shift()
        this.redoStack = []
        this.changed()
    }
    changed() {
        Object.assign(this.state, {dirty: true, checked: false, issues: [], path: [], link: null, notice: "",
            back: this.undoStack.length, forward: this.redoStack.length})
    }
    undo(redo = false) {
        if (!this.editing || this.state.pending) return
        const source = redo ? this.redoStack : this.undoStack
        if (!source.length) return
        const dest = redo ? this.undoStack : this.redoStack
        dest.push(this.snapshot())
        Object.assign(this.state, source.pop())
        this.changed()
    }
    select(id) {
        if (this.state.link) {
            const {from, port} = this.state.link
            this.link(this.node(from), port, id)
            return
        }
        Object.assign(this.state, {selectedId: id, preview: false, inspector: true})
    }
    focus(id) {
        const n = this.node(id)
        if (!n) return
        this.state.link = null
        this.select(id)
        requestAnimationFrame(() => this.canvas.el?.querySelector(`[data-node="${id}"]`)?.scrollIntoView({
            block: "nearest", inline: "nearest", behavior: "smooth",
        }))
    }
    add(type) {
        if (!this.editing || this.state.pending || this.state.graph.length >= 80) return
        const from = this.current
        const open = this.state.link || {from: from.id, port: this.outputs(from).find(k => !from.exits[k])}
        const id = "n" + Date.now().toString(36)
        const node = newNode(type, id)
        this.change()
        const [x, y] = this.state.layout[open.from]
        const pos = [Math.min(11800, x + WIDTH + 78), y]
        while (Object.values(this.state.layout).some(p => Math.abs(p[0]-pos[0]) < WIDTH + 20 &&
            Math.abs(p[1]-pos[1]) < 160) && pos[1] < 11600) pos[1] += 205
        this.state.graph.push(node)
        if (type === "queue") this.state.inputs[id] = "timeout"
        this.state.layout[id] = pos
        if (open.port) this.node(open.from).exits[open.port] = id
        this.state.palette = false
        this.focus(id)
    }
    remove() {
        if (!this.editing || this.state.pending || this.current.type === "start") return
        const id = this.current.id
        this.change()
        this.state.graph = removeNode(this.state.graph, id)
        delete this.state.layout[id]
        delete this.state.labels[id]
        this.state.selectedId = "start"
    }
    link(node, port, to) {
        if (!this.editing || this.state.pending) return
        if (to === "start" || to === node.id) {
            this.state.link = null
            return
        }
        this.change()
        if (to) node.exits[port] = to
        else delete node.exits[port]
        this.state.selectedId = node.id
    }
    startLink(node, port) {
        if (!this.editing || this.state.pending) return
        this.state.selectedId = node.id
        this.state.preview = false
        this.state.link = this.state.link?.from === node.id && this.state.link?.port === port ?
            null : {from: node.id, port}
    }
    editNumber(field, value) { this.edit(field, Number(value)) }
    edit(field, value) {
        if (!this.editing || value === this.current[field]) return
        this.change()
        this.current[field] = value
    }
    gatherMatch(value) {
        this.change()
        this.current.match = value
        if (!value) {
            this.current.equals = ""
            delete this.current.exits.matched
        }
    }
    gatherAnswer(index, key, value) {
        this.change()
        const node = this.current, item = node.answers[index]
        const selected = node.match && item.name === node.match
        if (key) item[key] = value
        else node.answers.splice(index, 1)
        if (selected) {
            node.match = key && item.type === "string" ? item.name : ""
            if (!node.match) {
                node.equals = ""
                delete node.exits.matched
            }
        }
    }
    choice(index, field, input) {
        const node = this.current, choice = node.choices[index]
        const value = input.value
        if (value === choice[field]) return
        // Drafts can contain duplicate keys. The exit belongs to the key,
        // so moving one duplicate must leave the other choice connected.
        const move = field === "key" && !node.choices.some((c, i) => i !== index && c.key === choice.key)
        const old = "key:" + choice.key, next = "key:" + value
        if (move && node.exits[old] && node.exits[next] && node.exits[old] !== node.exits[next]) {
            input.value = choice.key
            this.notify.add(_t("This key already routes to a different destination."), {type: "warning"})
            return
        }
        this.change()
        if (move && node.exits[old]) {
            node.exits[next] = node.exits[old]
            delete node.exits[old]
        }
        choice[field] = value
    }
    addChoice() {
        this.change()
        const n = this.current
        const keys = new Set(n.choices.map(c => c.key))
        let key = ""
        for (let i=1; i<=20; i++) {
            const digits = clamp(n.digits, 1, 6)
            const candidate = String(digits > 1 ? i : i % 10).padStart(digits, "0")
            if (!keys.has(candidate)) { key = candidate; break }
        }
        n.choices.push({key, speech: ""})
    }
    removeChoice(i) {
        this.change()
        const [choice] = this.current.choices.splice(i, 1)
        if (!this.current.choices.some(c => c.key === choice.key)) delete this.current.exits["key:" + choice.key]
    }
    resource(create = false) {
        const node = this.current
        const resModel = this.state.models[node.type]
        if (!this.editing || !resModel) return
        const select = async id => {
            const [rec] = await this.orm.read(resModel, [id], ["display_name"])
            // Undo can replace the graph objects while the name is loading.
            const target = this.node(node.id)
            if (!rec || !target || !this.editing || this.state.pending) return
            this.change()
            target.ref = id
            this.state.labels[target.id] = rec.display_name
        }
        const add = () => openFormDialog({
            resModel, title: sprintf(_t("Create %s"), this.title(node)), onRecordSaved: rec => select(rec.resId),
        })
        if (create) add()
        else openSelectDialog({
            resModel, title: sprintf(_t("Choose %s"), this.title(node)), multiSelect: false,
            onSelected: ids => select(ids[0]),
        })
    }
    clearResource() {
        this.change()
        delete this.current.ref
        delete this.state.labels[this.current.id]
    }

    begin(e, node) {
        if (e.button !== 0 || !this.editing || this.state.link || this.state.pending) return
        const [left, top] = this.state.layout[node.id]
        this.drag = {id: node.id, x: e.clientX, y: e.clientY, left, top, pointer: e.pointerId}
    }
    move(e) {
        const d = this.drag
        if (!d || d.pointer !== e.pointerId) return
        const dx = (e.clientX - d.x) / this.state.zoom, dy = (e.clientY - d.y) / this.state.zoom
        if (!d.moved && Math.abs(dx) + Math.abs(dy) < 5) return
        if (!d.moved) {
            this.change()
            this.state.selectedId = d.id
            d.moved = true
        }
        this.state.layout[d.id] = [d.left + dx, d.top + dy].map(c => clamp(Math.round(c / 5) * 5, 10, 11800))
    }
    finishDrag() { this.drag = null }
    zoom(delta) { this.state.zoom = clamp(Number((this.state.zoom + delta).toFixed(2)), 0.3, 1.5) }
    fit(reset = true) {
        const el = this.canvas.el
        if (!el) return
        const [width, height] = this.extent
        this.state.zoom = clamp(Math.min(el.clientWidth / width, el.clientHeight / height), reset ? 0.3 : 0.64, 1)
        el.scrollTo(0, 0)
    }
    arrange() {
        this.change()
        this.state.layout = arrange(this.state.graph)
        this.fit()
    }
    keydown(e) {
        if (e.key === "Escape") this.state.link = null
        if (!this.editing || this.state.pending || e.target.closest("input,textarea,select")) return
        if (e.key === "Delete") this.remove()
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") {
            e.preventDefault()
            this.undo(e.shiftKey)
        }
    }
}

registry.category("actions").add("connect_telnyx.flow_designer", FlowDesigner)
