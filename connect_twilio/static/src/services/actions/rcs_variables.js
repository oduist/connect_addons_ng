/** @odoo-module **/

import { Component, useProps, signal, xml } from "@odoo/owl"
import { registry } from "@web/core/registry"
import { useBus } from "@web/core/utils/hooks"
import { standardFieldProps } from "@web/views/fields/standard_field_props"

class RcsVariables extends Component {
    props = useProps({ ...standardFieldProps })
    static template = xml`
        <div t-ref="this.inputs" class="d-flex flex-column gap-2">
            <label t-foreach="this.entries" t-as="entry" t-key="entry[0]" class="d-flex align-items-center gap-2">
                <span class="text-muted text-nowrap" t-out="entry[0]"/>
                <input type="text" class="form-control" t-att-data-variable="entry[0]"
                    t-att-value="entry[1]" t-att-disabled="this.props.readonly"
                    autocomplete="off" t-on-change="this.commit"/>
            </label>
        </div>`

    setup() {
        this.inputs = signal.ref()
        useBus(this.props.record.model.bus, "NEED_LOCAL_CHANGES", (ev) => ev.detail.proms.push(this.commit()))
    }

    get entries() {
        const raw = this.props.record.data[this.props.name]
        return raw ? Object.entries(JSON.parse(raw)) : []
    }

    async commit() {
        const { record, name, readonly } = this.props
        if (!this.inputs() || readonly || !record.data[name]) {
            return
        }
        const values = JSON.parse(record.data[name])
        let changed = false
        for (const input of this.inputs().querySelectorAll("input[data-variable]")) {
            const key = input.dataset.variable
            if (Object.hasOwn(values, key) && values[key] !== input.value) {
                values[key] = input.value
                changed = true
            }
        }
        if (changed) {
            await record.update({ [name]: JSON.stringify(values) })
        }
    }
}

registry.category("fields").add("twilio_rcs_variables", { component: RcsVariables, supportedTypes: ["text"] })
