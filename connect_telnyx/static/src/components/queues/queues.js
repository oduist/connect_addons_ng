/** @odoo-module **/

import { Component, onMounted, onWillStart, onWillUnmount, proxy, usePlugin, useProps } from "@odoo/owl";
import { NotificationPlugin } from "@web/core/notifications/notification_plugin";
import { registry } from "@web/core/registry"
import { useService } from "@web/core/utils/hooks"
import { _t } from "@web/core/l10n/translation"
import { deserializeDateTime, formatDateTime } from "@web/core/l10n/dates"

export class MyQueues extends Component {
    static template = "connect_telnyx.MyQueues"
    props = useProps()

    setup() {
        this.orm = useService("orm")
        this.notify = usePlugin(NotificationPlugin)
        this.state = proxy({
            queues: [], devices: {}, busy: false, dnd: false, stale: false,
            edit: false, reason: "", pending: false, loading: false,
        })
        this.sequence = 0
        this.lastCheck = 0
        this.onVisible = () => {
            if (!document.hidden) this.refresh()
        }
        onWillStart(() => this.refresh(true))
        onMounted(() => {
            if (window.BroadcastChannel) {
                this.channel = new BroadcastChannel("connect_telnyx_queue_status")
                this.channel.onmessage = () => this.refresh()
            }
            document.addEventListener("visibilitychange", this.onVisible)
            this.timer = setInterval(this.onVisible, 15000)
        })
        onWillUnmount(() => {
            clearInterval(this.timer)
            this.channel?.close()
            document.removeEventListener("visibilitychange", this.onVisible)
        })
    }

    async refresh(manual = false) {
        if (this.state.pending) return
        const seq = ++this.sequence
        const devices = manual || Date.now() - this.lastCheck > 60000
        this.state.loading = true
        try {
            const result = await this.orm.call("connect.telnyx.queue", "my_queues", [devices])
            if (seq === this.sequence) {
                Object.assign(this.state, result, { stale: false })
                if (devices) this.lastCheck = Date.now()
            }
        } catch {
            if (seq === this.sequence) this.state.stale = true
        } finally {
            if (seq === this.sequence) this.state.loading = false
        }
    }

    async update(queue, state) {
        if (this.state.pending || this.state.stale) return
        const reason = state === "paused" ? this.state.reason.trim() : ""
        if (state === "paused" && !reason) return
        this.sequence++
        this.state.loading = false
        this.state.pending = queue.id
        try {
            const result = await this.orm.call("connect.telnyx.queue", "set_my_queue_status",
                [queue.id, state, queue.revision, reason])
            Object.assign(this.state, result)
            this.channel?.postMessage("refresh")
        } catch (error) {
            this.notify.add(error.data?.message || _t("Could not change your status. Refresh and try again."),
                { type: "warning" })
        } finally {
            Object.assign(this.state, { pending: false, edit: false, reason: "" })
            await this.refresh()
        }
    }

    label(key) {
        return {
            ready: _t("Signed in"), paused: _t("Paused"), out: _t("Signed out"),
            online: _t("Online"), offline: _t("Offline"), unknown: _t("Unknown"),
            unconfigured: _t("Not configured"),
        }[key]
    }

    since(value) {
        return formatDateTime(deserializeDateTime(value))
    }

    get noPhone() {
        return Object.values(this.state.devices).every(s => ["offline", "unconfigured"].includes(s))
    }
}

registry.category("actions").add("connect_telnyx.my_queues", MyQueues)
