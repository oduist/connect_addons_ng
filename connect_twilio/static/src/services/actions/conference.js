/** @odoo-module **/

const { Component } = owl;
const { useState } = owl.hooks;
const { xml } = owl.tags;
import { useEffect } from "@web/core/utils/hooks"
import { registry } from "@web/core/registry"
import { useService } from "@web/core/utils/hooks"
import { standardFieldProps, registerField } from "@connect/utils/fields"

class Consult extends Component {
    static props = { ...standardFieldProps }
    static template = xml`
        <div class="d-flex align-items-center gap-2">
            <input class="form-control" type="text" inputmode="numeric" maxlength="15"
                   placeholder="Twilio user extension" aria-label="Colleague extension"
                   t-model="state.extension" t-att-disabled="state.busy"/>
            <button type="button" class="btn btn-primary text-nowrap" t-on-click="consult"
                    t-att-disabled="!canDial">Hold and Consult</button>
        </div>`

    setup() {
        this.orm = useService("orm")
        this.state = useState({ extension: "", busy: false })
        // The pager reuses this component for the next conference.
        useEffect(() => { this.state.extension = "" }, () => [this.props.record.resId])
    }

    get canDial() {
        return !this.state.busy && /^\d{1,15}$/.test(this.state.extension)
    }

    async consult() {
        if (!this.canDial) {
            return
        }
        this.state.busy = true
        try {
            await this.orm.call("connect.twilio.conference", "action_consult", [
                [this.props.record.resId], this.state.extension,
            ])
            this.state.extension = ""
            await this.props.record.load()
        } finally {
            this.state.busy = false
        }
    }
}

registerField("twilio_consult", { component: Consult, supportedTypes: ["boolean"] })
