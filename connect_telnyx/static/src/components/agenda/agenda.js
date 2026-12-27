/** @odoo-module **/

import { Component, onWillStart, onWillUnmount, proxy, t, usePlugin, useProps } from "@odoo/owl";
import { NotificationPlugin } from "@web/core/notifications/notification_plugin";
import { registry } from "@web/core/registry"
import { Dialog } from "@web/core/dialog/dialog"
import { FormViewDialog } from "@web/views/view_dialogs/form_view_dialog"
import { useService } from "@web/core/utils/hooks"
import { useDebounced } from "@web/core/utils/timing"
import { deserializeDate, formatDate } from "@web/core/l10n/dates"
import { _t } from "@web/core/l10n/translation"
import { ActionPlugin } from "@web/webclient/actions/action_plugin";

export class ManualCall extends Component {
    static template = "connect_telnyx.ManualCall"
    static components = { Dialog }
    props = useProps({
        close: t.function(), number: t.string().optional(), activity: t.object().optional(),
        partnerId: t.number().optional(), saved: t.function(),
    })

    setup() {
        this.orm = useService("orm")
        this.title = _t("Log a call")
        this.state = proxy({
            number: this.props.number || "", result: "completed", direction: "outgoing",
            seconds: 0, summary: "", pending: false,
        })
    }

    async submit() {
        const s = this.state
        if (s.pending) return
        const options = {}
        if (this.props.activity) {
            options.activity_id = this.props.activity.id
            options.revision = this.props.activity.revision
        } else if (this.props.partnerId) {
            options.partner_id = this.props.partnerId
        }
        s.pending = true
        try {
            const id = await this.orm.call("connect.user", "telnyx_log_call", [
                s.number, s.direction, s.result, s.result === "completed" ? Number(s.seconds) : 0, s.summary,
            ], options)
            this.props.close()
            this.props.saved(id)
        } finally {
            s.pending = false
        }
    }
}

export class CallAgenda extends Component {
    static template = "connect_telnyx.CallAgenda"
    props = useProps()

    setup() {
        this.orm = useService("orm")
        this.action = usePlugin(ActionPlugin)
        this.dialog = useService("dialog")
        this.notify = usePlugin(NotificationPlugin)
        this.periods = [
            ["all", _t("All")], ["overdue", _t("Overdue")],
            ["today", _t("Today")], ["later", _t("Upcoming")],
        ]
        this.state = proxy({
            query: "", period: "all", counts: {}, rows: [], offset: 0, selected: null, pending: false,
            today: "", methods: [], method: "", drafts: {}, loading: false, waiting: false,
        })
        this.sequence = 0
        this.search = useDebounced(() => this.filter(this.state.period), 260)
        onWillStart(() => this.load())
        onWillUnmount(() => clearTimeout(this.timer))
    }

    get current() {
        return this.state.rows.find(row => row.id === this.state.selected)
    }

    get draft() {
        return this.state.drafts[this.state.selected]
    }

    date(value) {
        return formatDate(deserializeDate(value))
    }

    select(row) {
        this.state.selected = row?.id
        const target = row && JSON.stringify([row.model, row.res_id, row.partner_id, row.number])
        if (row && this.draft?.target !== target) {
            this.state.drafts[row.id] = {
                target,
                date: row.date, originalDate: row.date, result: row.call?.summary || "", follow: false, task: "", deadline: this.state.today,
            }
        }
        if (row && this.draft.originalDate !== row.date) {
            // Never carry an old deadline across a concurrent reschedule.
            // Other edits (notes and follow-up tasks) remain local.
            this.draft.originalDate = this.draft.date = row.date
        }
    }

    async load() {
        const s = this.state
        const request = ++this.sequence
        s.loading = true
        try {
            const value = await this.orm.call("connect.user", "telnyx_agenda", [s.query, s.period, s.offset])
            if (request !== this.sequence) return
            if (s.offset && !value.rows.length) {
                s.offset = Math.max(0, s.offset - 50)
                return this.load()
            }
            Object.assign(s, value)
            if (!s.methods.some(m => m.id === s.method)) {
                s.method = s.methods.find(m => m.id === "client")?.id || s.methods[0]?.id || ""
            }
            this.select(this.current || s.rows[0])
        } finally {
            if (request === this.sequence) s.loading = false
        }
    }

    filter(period, offset = 0) {
        this.state.period = period
        this.state.offset = offset
        return this.load()
    }

    open(model, id) {
        return this.action.doAction({
            type: "ir.actions.act_window", res_model: model, res_id: id, views: [[false, "form"]], target: "new",
        }, {onClose: () => this.load()})
    }

    manual(row) {
        const options = row ? {number: row.number, activity: row} : {}
        this.dialog.add(ManualCall, {...options, saved: async id => {
            this.notify.add(_t("Call saved."), {type: "success"})
            await this.load()
            if (row && this.current?.id === row.id && this.current.call?.id === id && !this.draft.result) {
                this.useSummary()
            }
            if (!row) this.open("connect.call", id)
        }})
    }

    useSummary() {
        const summary = this.current?.call?.summary
        if (summary) this.draft.result = summary
    }

    async newTask(row) {
        if (row !== this.current) return
        const draft = this.draft
        if (this.state.pending || this.state.loading || !row?.can_create_task || this.state.waiting === row.id) return
        this.state.pending = true
        try {
            const {model, context} = await this.orm.call("connect.user", "telnyx_agenda_task", [
                row.id, row.revision, row.call.id,
            ])
            if (this.current?.id !== row.id || this.draft !== draft) return
            this.dialog.add(FormViewDialog, {
                resModel: model, context, title: _t("New task"), preventCreate: true,
                onRecordSaved: record => {
                    draft.savedTask = {id: record.resId, model, callId: row.call.id}
                    this.notify.add(_t("Task saved."), {type: "success"})
                },
            })
        } finally {
            this.state.pending = false
        }
    }

    async change(command, row) {
        // A refresh can select another activity before Owl repaints the form.
        if (this.state.pending || this.state.loading || !row || row !== this.current) return
        const draft = this.draft
        const args = [row.id, row.revision]
        if (command === "call") args.push(this.state.method)
        if (command === "reschedule") {
            if (!draft.date || draft.date === row.date) return
            args.push(draft.date)
        }
        if (command === "finish") args.push(draft.result, row.can_follow && draft.follow ? draft.task : false, draft.deadline)
        this.state.pending = true
        try {
            await this.orm.call("connect.user", "telnyx_agenda_" + command, args)
            if (command === "call") {
                this.notify.add(_t("Calling your selected phone. Answer to connect."), {type: "info"})
                this.watchCall(row.id, row.call?.id)
            } else {
                if (command === "finish") {
                    if (this.state.waiting === row.id) {
                        // The completed activity can never report its call again.
                        // Polling on would block Call on every other activity.
                        clearTimeout(this.timer)
                        this.state.waiting = false
                    }
                    // The next render can precede the refresh RPC. Remove the
                    // completed selection together with its editor state.
                    this.state.rows = this.state.rows.filter(item => item.id !== row.id)
                    this.select(this.state.rows[0])
                    delete this.state.drafts[row.id]
                }
                this.notify.add(command === "finish" ? _t("Activity completed.") : _t("Call rescheduled."), {type: "success"})
                await this.load()
            }
        } finally {
            this.state.pending = false
        }
    }

    watchCall(id, previous) {
        clearTimeout(this.timer)
        this.state.waiting = id
        let attempts = 0
        const check = async () => {
            if (this.state.pending || this.state.loading) {
                this.timer = setTimeout(check, 2500)
                return
            }
            try {
                await this.load()
                const call = this.state.rows.find(row => row.id === id)?.call
                const ended = call && call.id !== previous &&
                    ["completed", "failed", "busy", "no-answer", "canceled"].includes(call.status)
                if (!ended && ++attempts < 30) {
                    this.timer = setTimeout(check, 3000)
                    return
                }
            } catch {
                this.notify.add(_t("Refresh the agenda to check the call."), {type: "warning"})
            }
            this.state.waiting = false
        }
        this.timer = setTimeout(check, 2500)
    }
}

registry.category("actions").add("connect_telnyx.call_agenda", CallAgenda)
