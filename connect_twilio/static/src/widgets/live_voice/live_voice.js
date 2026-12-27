/** @odoo-module **/

const { Component } = owl;
import { useEffect } from "@web/core/utils/hooks";
const { useState } = owl.hooks;
import {registry} from "@web/core/registry"
import {useService} from "@web/core/utils/hooks"
import {ConfirmationDialog} from "@web/core/confirmation_dialog/confirmation_dialog"
import {standardFieldProps, registerField} from "@connect/utils/fields"
import {_t} from "@web/core/l10n/translation"

export class TwilioLiveVoice extends Component {
    static template = "connect_twilio.LiveVoice"
    static props = {...standardFieldProps}

    setup() {
        this.orm = useService("orm")
        this.dialog = useService("dialog")
        this.state = useState({info: {}, busy: false, unavailable: false})
        this.epoch = 0
        useEffect(() => {
            this.state.info = {}
            this.state.busy = false
            const update = () => this.refresh()
            document.addEventListener("visibilitychange", update)
            update()
            return () => {
                this.epoch++
                clearTimeout(this.timer)
                document.removeEventListener("visibilitychange", update)
            }
        }, () => [this.props.record.resId])
    }

    async refresh() {
        const epoch = ++this.epoch
        clearTimeout(this.timer)
        const id = this.props.record.resId
        if (!id || document.hidden) {
            this.state.info = {}
            return
        }
        try {
            const info = await this.orm.call("connect.call", "twilio_live_snapshot", [[id]])
            if (epoch !== this.epoch) return
            this.state.info = info
            this.state.unavailable = false
            if (info.stop) {
                this.timer = setTimeout(() => this.refresh(), 2200)
            }
        } catch {
            if (epoch !== this.epoch) return
            // Never leave stale text on screen after access loss or a network interruption.
            this.state.info = {}
            this.state.unavailable = true
        }
    }

    start() {
        const {kind, start} = this.state.info
        const id = this.props.record.resId
        const body = kind === "caption" ?
            _t("Twilio will transcribe this call. Verify participant consent and charges before starting.") :
            _t("Twilio will send audio to the approved external receiver. Verify participant consent and charges.")
        this.dialog.add(ConfirmationDialog, {
            title: this.state.info.label,
            body,
            confirmLabel: _t("Start"),
            confirm: () => this.run(id, "action_twilio_start_live", start),
            // The dialog only shows its Cancel button when this is set.
            cancel: () => {},
        })
    }

    stop() {
        return this.run(this.props.record.resId, "action_twilio_stop_live", this.state.info.stop)
    }

    async run(id, method, key) {
        if (!key || this.state.busy || this.props.record.resId !== id) return
        clearTimeout(this.timer)
        this.epoch++
        this.state.busy = true
        this.state.info = {}
        try {
            await this.orm.call("connect.call", method, [[id], key])
        } finally {
            if (id === this.props.record.resId) {
                this.state.busy = false
                await this.refresh()
            }
        }
    }
}

registerField("connect_twilio_live", {
    component: TwilioLiveVoice,
    supportedTypes: ["boolean"],
})
