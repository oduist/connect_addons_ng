/** @odoo-module **/

import { BusPlugin } from "@bus/services/bus_plugin";
import { Component, onMounted, onWillDestroy, proxy, useListener, usePlugin, useProps } from "@odoo/owl";
import {registry} from "@web/core/registry"
import {useService} from "@web/core/utils/hooks"
import {_t} from "@web/core/l10n/translation"
import { ActionPlugin } from "@web/webclient/actions/action_plugin";

const MODEL = "connect.telnyx.supervision"
const SIGNAL = "connect_telnyx.supervision"

export class Supervision extends Component {
    static template = "connect_telnyx.Supervision"
    props = useProps()

    setup() {
        this.orm = useService("orm")
        this.action = usePlugin(ActionPlugin)
        this.state = proxy({board: null, busy: false, error: "", notice: ""})
        this.modes = [
            {id: "monitor", label: _t("Listen"), purpose: _t("Hear the conversation with your microphone muted.")},
            {id: "whisper", label: _t("Coach"), purpose: _t("Offer private guidance to the employee.")},
            {id: "barge", label: _t("Join"), purpose: _t("Speak to both people on the call.")},
        ]
        this.labels = {
            asking: _t("Waiting for the employee to approve your request."),
            joining: _t("Answer the call on your web phone."),
            active: _t("Connected. Hang up your line to leave."),
            ending: _t("Stop requested. Hang up your line. Disconnection has not been confirmed."),
            unknown: _t("Connection not confirmed. Check your web phone. Do not redial."),
        }
        const bus = usePlugin(BusPlugin)
        const refresh = () => {
            if (document.hidden) return
            if (this.state.busy) this.dirty = true
            else this.run(null)
        }
        bus.subscribe(SIGNAL, refresh)
        useListener(document, "visibilitychange", refresh)
        onMounted(() => {
            this.run()
            this.clock = setInterval(refresh, 8000)
        })
        onWillDestroy(() => {
            this.closed = true
            clearInterval(this.clock)
            bus.unsubscribe(SIGNAL, refresh)
        })
    }

    // A null command is a background refresh. It must not hide a failed request.
    async run(command, ...args) {
        const s = this.state
        if (s.busy || this.closed) return
        s.busy = true
        const current = s.board?.current
        try {
            if (command) {
                s.notice = ""
                await this.orm.call(MODEL, command, args)
            }
            const result = await this.orm.call(MODEL, "supervision_board", [])
            if (this.closed) return
            if (current && !result.current) s.notice = _t("Session closed in Odoo. Check the log for the outcome.")
            s.board = result
            if (command !== null || !this.requestFailed) {
                s.error = ""
                this.requestFailed = false
            }
        } catch (error) {
            if (this.closed) return
            s.board = null
            if (command === null && this.requestFailed) return
            s.error = error.data?.message || _t("Could not check supervision. Refresh before requesting assistance.")
            this.requestFailed = Boolean(command)
        } finally {
            if (!this.closed) {
                s.busy = false
                if (this.dirty) {
                    this.dirty = false
                    this.run(null)
                }
            }
        }
    }

    openLog() {
        this.action.doAction("connect_telnyx.telnyx_supervision_history")
    }
}

registry.category("actions").add("connect_telnyx.supervision", Supervision)
