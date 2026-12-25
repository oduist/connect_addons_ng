/** @odoo-module **/

const { Component } = owl;
const { useRef } = owl.hooks;
const { xml } = owl.tags;
import { registry } from "@web/core/registry"
import { useBus } from "@web/core/utils/hooks"
import { standardFieldProps, registerField } from "@connect/utils/fields"

class RcsVariables extends Component {
    static props = { ...standardFieldProps }
    static template = xml`
        <div t-ref="inputs" class="d-flex flex-column gap-2">
            <label t-foreach="entries" t-as="entry" t-key="entry[0]" class="d-flex align-items-center gap-2">
                <span class="text-muted text-nowrap" t-esc="entry[0]"/>
                <input type="text" class="form-control" t-att-data-variable="entry[0]"
                    t-att-value="entry[1]" t-att-disabled="props.readonly"
                    autocomplete="off" t-on-change="commit"/>
            </label>
        </div>`

    setup() {
        this.inputs = useRef("inputs")
        useBus(this.props.record.model.bus, "NEED_LOCAL_CHANGES", (ev) => ev.detail.proms.push(this.commit()))
    }

    get entries() {
        const raw = this.props.record.data[this.props.name]
        return raw ? Object.entries(JSON.parse(raw)) : []
    }

    async commit() {
        const { record, name, readonly } = this.props
        if (!this.inputs.el || readonly || !record.data[name]) {
            return
        }
        const values = JSON.parse(record.data[name])
        let changed = false
        for (const input of this.inputs.el.querySelectorAll("input[data-variable]")) {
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

registerField("twilio_rcs_variables", { component: RcsVariables, supportedTypes: ["text"] })
