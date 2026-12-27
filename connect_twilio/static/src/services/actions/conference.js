/** @odoo-module **/

import { Component, useLayoutEffect, useProps, proxy, xml } from "@odoo/owl"
import { registry } from "@web/core/registry"
import { useService } from "@web/core/utils/hooks"
import { standardFieldProps } from "@web/views/fields/standard_field_props"

class Consult extends Component {
    props = useProps({ ...standardFieldProps })
    static template = xml`
        <div class="d-flex align-items-center gap-2">
            <input class="form-control" type="text" inputmode="numeric" maxlength="15"
                   placeholder="Twilio user extension" aria-label="Colleague extension"
                   t-model="this.state.extension" t-att-disabled="this.state.busy"/>
            <button type="button" class="btn btn-primary text-nowrap" t-on-click="this.consult"
                    t-att-disabled="!this.canDial">Hold and Consult</button>
        </div>`

    setup() {
        this.orm = useService("orm")
        this.state = proxy({ extension: "", busy: false })
        // The pager reuses this component for the next conference.
        useLayoutEffect(() => { this.state.extension = "" }, () => [this.props.record.resId])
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

registry.category("fields").add("twilio_consult", { component: Consult, supportedTypes: ["boolean"] })
