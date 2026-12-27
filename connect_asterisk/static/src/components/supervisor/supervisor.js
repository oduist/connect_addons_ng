/** @odoo-module **/

import { Component, onMounted, onWillStart, onWillUnmount, proxy, usePlugin, useProps } from "@odoo/owl"
import { ActionPlugin } from "@web/webclient/actions/action_plugin"
import { registry } from "@web/core/registry"
import { useService } from "@web/core/utils/hooks"
import { _t } from "@web/core/l10n/translation"
import { duration } from "@connect/components/dashboard/metrics"

const model = "connect.asterisk.supervision"

export class Supervisor extends Component {
    static template = "connect_asterisk.Supervisor"
    props = useProps()

    setup() {
        this.orm = useService("orm")
        this.action = usePlugin(ActionPlugin)
        this.notification = useService("notification")
        this.state = proxy({
            report: null, days: 7, queue: "", error: "", updated: "",
            busy: false, target: null, mode: "", reason: "",
        })
        this.duration = duration
        this.request = 0
        onWillStart(() => this.refresh())
        onMounted(() => {
            this.timer = setInterval(() => {
                if (!document.hidden && !this.loading && !this.state.busy) this.refresh()
            }, 5000)
        })
        onWillUnmount(() => clearInterval(this.timer))
    }

    async refresh() {
        const seq = ++this.request
        this.loading = true
        try {
            const report = await this.orm.call(model, "dashboard", [this.state.days, this.state.queue || false])
            if (seq !== this.request) return
            this.state.report = report
            this.state.error = ""
            this.state.updated = new Date().toLocaleTimeString()
            if (this.state.target && !report.calls.some(c => c.target === this.state.target)) {
                this.cancel()
                this.notification.add(_t("This call is no longer available for supervision."), {type: "warning"})
            }
        } catch (error) {
            if (seq === this.request) {
                // Keep the typed reason: the next poll checks that the call is still there.
                this.state.error = error.data?.message || _t("Could not refresh calls. Check the connection and try again.")
            }
        } finally {
            if (seq === this.request) this.loading = false
        }
    }

    setFilter(key, value) {
        this.state[key] = value
        this.cancel()
        return this.refresh()
    }

    select(call, mode) {
        this.state.target = call.target
        this.state.mode = mode
        this.state.reason = ""
    }

    cancel() {
        this.state.target = null
        this.state.reason = ""
    }

    async submit() {
        if (this.state.busy || !this.state.target || !this.state.reason.trim()) return
        this.state.busy = true
        try {
            await this.orm.call(model, "action_supervise", [this.state.target, this.state.mode, this.state.reason])
            this.cancel()
            this.notification.add(_t("Request logged. Answer your supervisor phone if it rings."), {type: "info"})
            await this.refresh()
        } finally {
            this.state.busy = false
        }
    }

    openCall(id) {
        this.action.doAction({type: "ir.actions.act_window", res_model: "connect.call",
                              views: [[false, "form"]], res_id: id})
    }
}

registry.category("actions").add("connect_asterisk.supervisor", Supervisor)
