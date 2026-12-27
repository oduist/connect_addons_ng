/** @odoo-module **/

const { Component } = owl;
const { useState } = owl.hooks;
const { xml } = owl.tags;
import { useEffect } from "@web/core/utils/hooks"
import { registry } from "@web/core/registry"
import { useService } from "@web/core/utils/hooks"
import { standardFieldProps, registerField } from "@connect/utils/fields"

class VoiceNote extends Component {
    static props = { ...standardFieldProps }
    static template = xml`
        <div class="d-flex align-items-center gap-2">
            <input type="text" class="form-control" placeholder="Private note for this browser phone"
                   aria-label="Private call note" maxlength="512" t-model="state.note"
                   t-att-disabled="state.busy" t-on-input="onInput"/>
            <button type="button" class="btn btn-primary text-nowrap" t-on-click="send"
                    t-att-disabled="state.busy or !state.note.trim()">Send Note</button>
        </div>`

    setup() {
        this.orm = useService("orm")
        this.notifications = useService("notification")
        this.state = useState({ note: "", busy: false })
        // The pager reuses this component. A draft belongs to one call only.
        useEffect(() => {
            this.requestId = null
            this.state.note = ""
        }, () => [this.props.record.resId])
    }

    onInput() {
        this.requestId = null
    }

    async send() {
        if (this.state.busy || !this.state.note.trim()) {
            return
        }
        this.state.busy = true
        try {
            // Retain the same idempotency key after an uncertain result.
            this.requestId ||= crypto.randomUUID().replaceAll("-", "")
            await this.orm.call("connect.channel", "action_twilio_send_note", [
                [this.props.record.resId], this.state.note, this.requestId,
            ])
            this.requestId = null
            this.state.note = ""
            this.notifications.add("Twilio accepted the note. Waiting for acknowledgement.", { type: "info" })
            await this.props.record.load()
        } finally {
            this.state.busy = false
        }
    }
}

registerField("twilio_voice_note", {
    component: VoiceNote, supportedTypes: ["boolean"],
})
