/** @odoo-module **/

import { Component, t, useProps } from "@odoo/owl"
import { registry } from "@web/core/registry"
import { _t } from "@web/core/l10n/translation"
import { duration } from "@connect/components/dashboard/metrics"

class TelnyxQueueDashboard extends Component {
    static template = "connect_telnyx.QueueDashboard"
    props = useProps({ report: t.object(), open: t.function() })
    setup() {
        this.duration = duration
        this.columns = [
            {key: "total", label: _t("Offered"), states: []},
            {key: "answered", label: _t("Answered"), states: ["answered"]},
            {key: "callback", label: _t("Callback requested"), states: ["callback"]},
            {key: "lost", label: _t("Left unanswered"), states: ["ended", "timeout", "overflow"]},
            {key: "ended", label: _t("Caller left"), states: ["ended"]},
            {key: "timeout", label: _t("Timed out"), states: ["timeout"]},
            {key: "overflow", label: _t("Overflow"), states: ["overflow"]},
            {key: "open", label: _t("Still waiting"), states: ["waiting", "ringing"]},
        ]
    }
    details(row, column) {
        const domain = [...(row?.filter || [["telnyx_queue_id", "!=", false]])]
        if (column.states.length) domain.push(["telnyx_queue_state", "in", column.states])
        this.props.open(domain, row?.name || column.label)
    }
}
registry.category("connect.call_dashboard").add("telnyx", {
    component: TelnyxQueueDashboard,
    title: _t("Telnyx call dashboard"),
    selectors: r => r?.extra?.queues && !r.aggregate_only ?
        [{key: "queue", model: "connect.telnyx.queue", label: _t("Queue")}] : [],
})
