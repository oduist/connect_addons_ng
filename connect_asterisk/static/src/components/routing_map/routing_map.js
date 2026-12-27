/** @odoo-module **/

const { Component } = owl;
const { onWillStart } = owl.hooks;
import { useEffect } from "@web/core/utils/hooks";
const { useExternalListener } = owl.hooks;
const { useRef } = owl.hooks;
const { useState } = owl.hooks;
import { registry } from "@web/core/registry"
import { useService } from "@web/core/utils/hooks"
import { _t } from "@web/core/l10n/translation"

const icons = {
    user: "user", queue: "users", rule: "random", provider: "globe", dial: "phone",
    ivr: "th", mailbox: "envelope", conference: "microphone", mobile: "mobile",
    feature: "asterisk", stop: "ban", application: "list-ol",
}

function indexBranch(node, key = "0") {
    node.key = key
    node.icon = "fa fa-" + (icons[node.kind] || "phone")
    node.children.forEach((child, index) => indexBranch(child, key + "." + index))
}

/** A trace is a read-only server projection. No client-side PBX or provider calls. */
export class RoutingMap extends Component {
    static template = "connect_asterisk.RoutingMap"
    static props = { "*": true }

    setup() {
        this.orm = useService("orm")
        this.action = useService("action")
        this.canvas = useRef("canvas")
        this.tree = useRef("tree")
        this.details = useRef("details")
        this.state = useState({
            source: "applied", direction: "in", number: "", provider: null,
            report: null, focus: null, scale: 1, loading: false, forbidden: false, error: "",
        })
        this.requestId = 0
        onWillStart(() => this.trace(null))
        useEffect(() => this.fit(), () => [this.state.report?.root])
        useExternalListener(window, "resize", () => this.fit())
    }

    async trace(number = this.state.number.trim()) {
        const s = this.state
        const current = ++this.requestId
        s.error = ""
        if (number && !/^(?:[+]?[0-9]{1,20}|[*#][*#0-9]{1,6})$/.test(number)) {
            s.error = _t("Use up to 20 digits and an optional leading +, or a feature code.")
            s.loading = false
            return
        }
        s.loading = true
        try {
            const report = await this.orm.call("connect.asterisk.route", "routing_map", [],
                { source: s.source, direction: s.direction, provider: s.provider, digits: number })
            if (current !== this.requestId) return
            if (report.root) indexBranch(report.root)
            s.report = report
            s.provider = report.provider
            s.number = report.digits
            s.focus = report.root?.children.find(n => n.kind === "rule") || report.root
        } catch (e) {
            if (current === this.requestId) {
                s.forbidden = e.data?.name === "odoo.exceptions.AccessError"
                s.report = null
                s.focus = null
                s.error = e.data?.message || _t("Could not load this route. Refresh to try again.")
            }
        } finally {
            if (current === this.requestId) s.loading = false
        }
    }

    change(key, value) {
        this.state[key] = value
        this.trace(key === "source" && this.state.report?.root ? this.state.number.trim() : null)
    }

    select(node, reveal = false) {
        this.state.focus = node
        if (reveal) {
            this.tree.el.querySelector('[data-path="' + node.key + '"]')?.scrollIntoView({
                block: "nearest", inline: "center",
            })
        } else if (window.matchMedia("(max-width: 760px)").matches) {
            this.details.el.scrollIntoView({ block: "nearest" })
        }
    }

    drill(number) {
        this.state.direction = "dial"
        this.trace(number)
    }

    fit() {
        const tree = this.tree.el
        const canvas = this.canvas.el
        if (!tree || !canvas) return
        this.state.scale = window.matchMedia("(max-width: 760px)").matches ? 1 :
            Math.max(0.7, Math.min(1, (canvas.clientWidth - 28) / tree.offsetWidth,
                (canvas.clientHeight - 24) / tree.offsetHeight))
        this.center()
    }

    zoom(delta) {
        this.state.scale = Math.round(Math.max(0.5, Math.min(1.5, this.state.scale + delta)) * 100) / 100
        this.center()
    }

    center() {
        requestAnimationFrame(() => {
            const canvas = this.canvas.el
            if (!canvas) return
            canvas.scrollLeft = (canvas.scrollWidth - canvas.clientWidth) / 2
            canvas.scrollTop = 0
        })
    }

    get percentage() {
        return Math.round(this.state.scale * 100) + "%"
    }
}

registry.category("actions").add("connect_asterisk.routing_map", RoutingMap)
