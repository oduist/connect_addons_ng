/** @odoo-module **/

import { Component, useLayoutEffect, useProps, signal, proxy, xml } from "@odoo/owl"
import { registry } from "@web/core/registry"
import { useService } from "@web/core/utils/hooks"
import { standardFieldProps } from "@web/views/fields/standard_field_props"

class SenderVerification extends Component {
    props = useProps({ ...standardFieldProps })
    static template = xml`
        <div class="d-flex align-items-center gap-2">
            <input t-ref="this.code" class="form-control" type="password" inputmode="numeric"
                   autocomplete="one-time-code" maxlength="6" placeholder="6-digit code"
                   aria-label="Sender verification code" t-on-input="this.validate" t-att-disabled="this.state.busy"/>
            <button type="button" class="btn btn-primary text-nowrap" t-on-click="this.verify"
                    t-att-disabled="this.state.busy || !this.state.valid">Verify Sender</button>
        </div>`

    setup() {
        this.orm = useService("orm")
        this.code = signal.ref()
        this.state = proxy({ valid: false, busy: false })
        // The pager reuses this component. A code belongs to one sender only.
        useLayoutEffect(() => {
            this.code().value = ""
            this.state.valid = false
        }, () => [this.props.record.resId])
    }

    validate() {
        this.state.valid = /^[0-9]{6}$/.test(this.code().value)
    }

    async verify() {
        if (this.state.busy || !this.state.valid) {
            return
        }
        // Never put this value on the Odoo form record, URL, or browser storage.
        const value = this.code().value
        this.code().value = ""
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

registry.category("fields").add("twilio_sender_verification", {
    component: SenderVerification, supportedTypes: ["boolean"],
})
