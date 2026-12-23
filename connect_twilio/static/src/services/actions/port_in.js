/** @odoo-module **/

import { Component, useProps, useLayoutEffect, signal, proxy, xml } from "@odoo/owl"
import { registry } from "@web/core/registry"
import { _t } from "@web/core/l10n/translation"
import { useService } from "@web/core/utils/hooks"
import { standardFieldProps } from "@web/views/fields/standard_field_props"

class PortIn extends Component {
    props = useProps({ ...standardFieldProps })
    static template = xml`
        <div class="d-flex flex-column gap-2">
            <div class="d-flex flex-wrap gap-3">
                <label class="d-flex flex-column gap-1">
                    Carrier account number
                    <input type="password" t-ref="this.carrier" autocomplete="off" maxlength="64"
                           class="form-control" t-att-disabled="this.state.busy" t-on-input="this.validate"/>
                </label>
                <label t-if="this.needsPin" class="d-flex flex-column gap-1">
                    Carrier PIN
                    <input type="password" t-ref="this.pin" autocomplete="one-time-code" maxlength="64"
                           class="form-control" t-att-disabled="this.state.busy" t-on-input="this.validate"/>
                </label>
            </div>
            <label>
                <input type="checkbox" class="form-check-input me-2" t-ref="this.allow"
                       t-on-change="this.validate" t-att-disabled="this.state.busy"/>
                I authorize Twilio to contact the signer and start this transfer.
            </label>
            <div>
                <button type="button" class="btn btn-primary" t-on-click="this.submit"
                        t-att-disabled="!this.state.ready || this.state.busy">Submit port request</button>
            </div>
        </div>`

    setup() {
        this.notice = useService("notification")
        this.carrier = signal.ref()
        this.pin = signal.ref()
        this.allow = signal.ref()
        this.state = proxy({ busy: false, ready: false })
        useLayoutEffect(() => this.clear(), () => [
            this.props.record.resId, this.props.record.data.review_revision,
        ])
    }

    clear() {
        this.carrier().value = ""
        if (this.pin()) {
            this.pin().value = ""
        }
        this.allow().checked = false
        this.state.ready = false
    }

    get needsPin() {
        return this.props.record.data[this.props.name]
    }

    validate() {
        this.state.ready = Boolean(this.carrier().value && (!this.needsPin || this.pin()?.value)
            && this.allow().checked)
    }

    async submit() {
        const { record } = this.props
        if (!this.state.ready || this.state.busy) {
            return
        }
        this.state.busy = true
        const data = new URLSearchParams({
            csrf_token: odoo.csrf_token,
            revision: record.data.review_revision,
            carrier: this.carrier().value,
            pin: this.pin()?.value || "",
            authorize: "yes",
        })
        this.clear()
        try {
            if (await record.isDirty()) {
                this.notice.add(_t("Save and review your changes before entering carrier details."), { type: "warning" })
                return
            }
            const result = await fetch("/twilio/number/order/" + record.resId + "/port", {
                method: "POST", body: data, redirect: "error", credentials: "same-origin", cache: "no-store",
            })
            if (result.status !== 202) {
                this.notice.add(_t("Check the order, your permissions and the carrier details. Refresh before trying again."), { type: "danger" })
            }
            await record.load()
        } catch {
            this.notice.add(_t("Refresh the order and check its status before taking any further action."), { type: "warning" })
        } finally {
            this.state.busy = false
        }
    }
}

registry.category("fields").add("twilio_port_in", { component: PortIn, supportedTypes: ["boolean"] })
