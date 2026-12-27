/** @odoo-module **/

const { Component } = owl;
const { onWillStart } = owl.hooks;
const { useState } = owl.hooks;
import { registry } from "@web/core/registry"
import { useService } from "@web/core/utils/hooks"
import { _t } from "@web/core/l10n/translation"
import { Many2XAutocomplete } from "@connect/utils/fields"
import { change, duration, trend } from "./metrics"

const panels = registry.category("connect.call_dashboard")
const initialFilters = () => ({direction: "", status: "", recorded: false})
const { DateTime } = luxon

export class CallDashboard extends Component {
    static template = "connect.CallDashboard"
    static components = { Many2XAutocomplete }
    static props = { "*": true }

    setup() {
        this.orm = useService("orm")
        this.action = useService("action")
        this.scope = this.props.action?.params?.scope || "all"
        this.panel = panels.get(this.scope, null)
        this.open = this.open.bind(this)
        this.request = 0
        this.state = useState({
            report: null, days: 7, start: "", end: "", loading: true, error: "", company: false,
            filters: initialFilters(), selected: {}, expanded: false, key: "total", index: -1,
        })
        this.metrics = [
            {key: "total", label: _t("Conversations"), filter: []},
            {key: "incoming", label: _t("Incoming"), filter: [["direction", "=", "incoming"]]},
            {key: "outgoing", label: _t("Outgoing"), filter: [["direction", "=", "outgoing"]]},
            {key: "handled", label: _t("Handled"), filter: [["handled_call", "=", true]]},
            {key: "seconds", label: _t("Total duration"), filter: []},
            {key: "average", label: _t("Average duration"), filter: []},
        ]
        this.ranks = [{key: "employees", label: _t("Leading employees"), detail: _t("Placed or answered")},
                      {key: "countries", label: _t("Contact countries"), detail: _t("Linked contacts")}]
        this.duration = duration
        onWillStart(() => this.reload())
    }

    get selectors() {
        return [
            {key: "employee", label: _t("Employee"), model: "res.users", domain: [["share", "=", false]]},
            ...(!this.state.company ? [{key: "contact", label: _t("Contact"), model: "res.partner"}] : []),
            {key: "country", label: _t("Contact country"), model: "res.country"},
            ...(this.panel?.selectors(this.state.report) || []),
        // OWL 1 templates have no component as "this" outside event handlers.
        ].map(field => ({
            ...field, getDomain: () => field.domain || [], update: rows => this.select(field.key, rows?.[0]),
        }))
    }
    // OWL 1 resolves a dynamic component by its tag name.
    get Panel() { return this.panel?.component }
    get title() { return this.panel?.title || _t("Call dashboard") }
    get filterCount() { return Object.values(this.state.filters).filter(Boolean).length }
    get metric() { return this.metrics.find(row => row.key === this.state.key) }
    get chart() {
        const r = this.state.report
        return trend(r.current.days, r.previous.days, this.state.key)
    }
    get index() {
        return this.state.index < 0 ? this.state.report.current.days.length - 1 : this.state.index
    }
    async reload() {
        const token = ++this.request
        const s = this.state
        const preset = Boolean(s.days)
        s.loading = true
        s.error = ""
        try {
            if (!preset && (!s.start || !s.end || s.start > s.end)) throw new Error(_t("Check the date range."))
            const data = await this.orm.call("connect.call", "call_dashboard", [
                this.scope, preset ? false : s.start, preset ? false : s.end, {...s.filters}, s.days || 7, s.company,
            ])
            if (token !== this.request) return
            Object.assign(s, {report: data, start: data.current.start, end: data.current.end, index: -1})
        } catch (e) {
            if (token === this.request) s.error = e.data?.message || e.message || _t("Unable to load calls.")
        } finally {
            if (token === this.request) s.loading = false
        }
    }
    preset(days) {
        this.state.days = days
        return this.reload()
    }
    switchScope() {
        this.state.company = !this.state.company
        Object.assign(this.state, {filters: initialFilters(), selected: {}, expanded: false})
        return this.reload()
    }
    clear() {
        Object.assign(this.state, {filters: initialFilters(), selected: {}})
        return this.reload()
    }
    select(key, record) {
        if (record && !record.display_name) {
            return this.orm.read(this.selectors.find(f => f.key === key).model, [record.id], ["display_name"])
                .then(rows => this.select(key, rows[0] || false))
        }
        this.state.selected[key] = record?.display_name || ""
        this.state.filters[key] = record?.id || false
        return this.reload()
    }
    input(key, value) {
        this.state.filters[key] = value
        return this.reload()
    }
    date(value) { return DateTime.fromISO(value).toLocaleString({day: "numeric", month: "short"}) }
    range(period) {
        return period.start === period.end ? this.date(period.start) : this.date(period.start) + " – " + this.date(period.end)
    }
    format(key, value) {
        return key === "seconds" || key === "average" ? duration(value) : value.toLocaleString()
    }
    delta(key) {
        const r = this.state.report
        const pct = change(r.current.summary[key], r.previous.summary[key])
        return pct === null ? _t("New") : (pct > 0 ? "+" : "") + pct.toLocaleString() + "%"
    }
    pick(event) {
        const box = event.currentTarget.getBoundingClientRect()
        const n = this.state.report.current.days.length
        this.state.index = Math.min(n - 1, Math.max(0, Math.round((event.clientX - box.left) * (n - 1) / box.width)))
    }
    move(event) {
        const size = this.state.report.current.days.length
        if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
            event.preventDefault()
            this.state.index = Math.min(size - 1, Math.max(0, this.index + (event.key === "ArrowLeft" ? -1 : 1)))
        }
    }
    open(extra = [], title = "", day = null) {
        const report = this.state.report
        if (report.aggregate_only || this.state.loading) return
        return this.action.doAction({
            type: "ir.actions.act_window", res_model: "connect.call", name: title || _t("Conversations"),
            views: [[false, "list"], [false, "form"], [false, "pivot"], [false, "calendar"]],
            search_view_id: [report.search_view, ""],
            domain: [...(day ? [...report.base, ...day.period] : report.current.domain), ...extra],
        })
    }
}
registry.category("actions").add("connect.call_dashboard", CallDashboard)
