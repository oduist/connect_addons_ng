/** @odoo-module **/

import { Component, onMounted, onWillStart, onWillUnmount, proxy, usePlugin, useProps } from "@odoo/owl";
import { NotificationPlugin } from "@web/core/notifications/notification_plugin";
import { registry } from "@web/core/registry"
import { useService } from "@web/core/utils/hooks"
import { _t } from "@web/core/l10n/translation"
import { duration } from "@connect/components/dashboard/metrics"
import { availableAgent, keepSelections } from "./dispatch_selection"

const MODEL = "connect.telnyx.queue"

export class DispatchBoard extends Component {
    static template = "connect_telnyx.DispatchBoard"
    // A reloaded client action has no name of its own.
    static displayName = _t("Waiting calls")
    props = useProps()

    setup() {
        this.orm = useService("orm")
        this.notify = usePlugin(NotificationPlugin)
        this.queue = this.props.action.params.queue_id
        this.duration = duration
        this.state = proxy({
            name: this.props.action.name, rows: [], selected: {}, interval: 0,
            pending: false, loading: false, stale: false,
        })
        this.refreshVisible = () => {
            if (!document.hidden) this.refresh()
        }
        onWillStart(() => this.refresh())
        onMounted(() => {
            // Odoo restores a reloaded client action from its URL state only.
            this.props.updateActionState?.({ queue_id: this.queue })
            if (this.state.name) this.env.config?.setDisplayName?.(this.state.name)
            document.addEventListener("visibilitychange", this.refreshVisible)
            this.timer = setInterval(this.refreshVisible, 3000)
        })
        onWillUnmount(() => {
            clearInterval(this.timer)
            document.removeEventListener("visibilitychange", this.refreshVisible)
        })
    }

    async refresh() {
        const s = this.state
        if (s.loading || s.pending) return
        s.loading = true
        try {
            const result = await this.orm.call(MODEL, "dispatch_board", [[this.queue]])
            const selected = keepSelections(s.rows, result.rows, s.selected)
            Object.assign(s, result, { selected, stale: false })
        } catch {
            Object.assign(s, { selected: {}, rows: [], stale: true })
        } finally {
            s.loading = false
        }
    }

    selectAgent(row, value) {
        this.state.selected[row.id] = availableAgent(row, value)
    }

    async offer(row) {
        const s = this.state
        const agent = s.selected[row.id]
        if (s.loading || s.pending || s.stale || !agent || !row.agents.some(a => a.id === agent)) return
        s.pending = row.id
        try {
            await this.orm.call(MODEL, "offer_waiting_call", [[this.queue], row.id, row.index, agent])
            this.notify.add(_t("Offer requested. The phone will ring at the next queue check if still available."),
                { type: "success" })
        } catch (error) {
            this.notify.add(error.data?.message || _t("The offer could not be confirmed. Check the waiting list."),
                { type: "warning" })
        } finally {
            delete s.selected[row.id]
            s.pending = false
            await this.refresh()
        }
    }
}

registry.category("actions").add("connect_telnyx.dispatch_board", DispatchBoard)
