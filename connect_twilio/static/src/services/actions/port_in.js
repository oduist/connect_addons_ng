/** @odoo-module **/

const { Component } = owl;
import { useEffect } from "@web/core/utils/hooks";
const { useRef } = owl.hooks;
const { useState } = owl.hooks;
const { xml } = owl.tags;
import { registry } from "@web/core/registry"
import { _t } from "@web/core/l10n/translation"
import { useService } from "@web/core/utils/hooks"
import { standardFieldProps, registerField } from "@connect/utils/fields"

class PortIn extends Component {
    static props = { ...standardFieldProps }
    static template = xml`
        <div class="d-flex flex-column gap-2">
            <div class="d-flex flex-wrap gap-3">
                <label class="d-flex flex-column gap-1">
                    Carrier account number
                    <input type="password" t-ref="carrier" autocomplete="off" maxlength="64"
                           class="form-control" t-att-disabled="state.busy" t-on-input="validate"/>
                </label>
                <label t-if="needsPin" class="d-flex flex-column gap-1">
                    Carrier PIN
                    <input type="password" t-ref="pin" autocomplete="one-time-code" maxlength="64"
                           class="form-control" t-att-disabled="state.busy" t-on-input="validate"/>
                </label>
            </div>
            <label>
                <input type="checkbox" class="form-check-input me-2" t-ref="allow"
                       t-on-change="validate" t-att-disabled="state.busy"/>
                I authorize Twilio to contact the signer and start this transfer.
            </label>
            <div>
                <button type="button" class="btn btn-primary" t-on-click="submit"
                        t-att-disabled="!state.ready or state.busy">Submit port request</button>
            </div>
        </div>`

    setup() {
        this.notice = useService("notification")
        this.carrier = useRef("carrier")
        this.pin = useRef("pin")
        this.allow = useRef("allow")
        this.state = useState({ busy: false, ready: false })
        useEffect(() => this.clear(), () => [
            this.props.record.resId, this.props.record.data.review_revision,
        ])
    }

    clear() {
        this.carrier.el.value = ""
        if (this.pin.el) {
            this.pin.el.value = ""
        }
        this.allow.el.checked = false
        this.state.ready = false
    }

    get needsPin() {
        return this.props.record.data[this.props.name]
    }

    validate() {
        this.state.ready = Boolean(this.carrier.el.value && (!this.needsPin || this.pin.el?.value)
            && this.allow.el.checked)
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
            carrier: this.carrier.el.value,
            pin: this.pin.el?.value || "",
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

registerField("twilio_port_in", { component: PortIn, supportedTypes: ["boolean"] })
