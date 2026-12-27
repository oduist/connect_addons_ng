/** @odoo-module **/

const { Component } = owl;
const { useRef } = owl.hooks;
const { useState } = owl.hooks;
const { xml } = owl.tags;
import { useEffect } from "@web/core/utils/hooks"
import { registry } from "@web/core/registry"
import { useService } from "@web/core/utils/hooks"
import { standardFieldProps, registerField } from "@connect/utils/fields"

class SenderVerification extends Component {
    static props = { ...standardFieldProps }
    static template = xml`
        <div class="d-flex align-items-center gap-2">
            <input t-ref="code" class="form-control" type="password" inputmode="numeric"
                   autocomplete="one-time-code" maxlength="6" placeholder="6-digit code"
                   aria-label="Sender verification code" t-on-input="validate" t-att-disabled="state.busy"/>
            <button type="button" class="btn btn-primary text-nowrap" t-on-click="verify"
                    t-att-disabled="state.busy || !state.valid">Verify Sender</button>
        </div>`

    setup() {
        this.orm = useService("orm")
        this.code = useRef("code")
        this.state = useState({ valid: false, busy: false })
        // The pager reuses this component. A code belongs to one sender only.
        useEffect(() => {
            this.code.el.value = ""
            this.state.valid = false
        }, () => [this.props.record.resId])
    }

    validate() {
        this.state.valid = /^[0-9]{6}$/.test(this.code.el.value)
    }

    async verify() {
        if (this.state.busy || !this.state.valid) {
            return
        }
        // Never put this value on the Odoo form record, URL, or browser storage.
        const value = this.code.el.value
        this.code.el.value = ""
        this.state.valid = false
        this.state.busy = true
        try {
            await this.orm.call("connect.whatsapp_sender", "action_twilio_verify_sender", [
                [this.props.record.resId], value,
            ])
            await this.props.record.load()
        } finally {
            this.state.busy = false
        }
    }
}

registerField("twilio_sender_verification", {
    component: SenderVerification, supportedTypes: ["boolean"],
})
