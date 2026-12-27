/** @odoo-module **/

import { Component, t, useProps, xml } from "@odoo/owl"
import { Dialog } from "@web/core/dialog/dialog"
import { _t } from "@web/core/l10n/translation"

class CallingDevice extends Component {
    static components = { Dialog }
    props = useProps({ close: t.function(), phone: t.string(), methods: t.array(), selected: t.function(), native: t.string() })
    static template = xml`
        <Dialog title="this.title" size="'sm'" footer="false">
            <div class="d-grid gap-2 o_tnx_call_methods">
                <strong class="fs-4 mb-2 text-break" t-out="this.props.phone"/>
                <button t-foreach="this.props.methods" t-as="method" t-key="method.id"
                        class="btn btn-outline-primary d-flex align-items-center gap-3 p-3 text-start"
                        t-on-click="() => this.pick(method)">
                    <i class="oi oi-filled oi-lg" t-att-data-icon="method.id === 'client' ? 'headphones' : 'phone'"/>
                    <span class="text-break"><b t-out="method.name"/>
                        <small class="d-block" t-if="method.id !== 'client'">Answer this phone to connect the call</small>
                    </span>
                </button>
                <a t-if="this.props.native" class="btn btn-outline-secondary d-flex align-items-center gap-3 p-3 text-start"
                   t-att-href="this.props.native" t-on-click="this.props.close">
                    <i class="oi oi-lg" data-icon="smartphone"/>
                    <span>Mobile dialer<small class="d-block">Outside Connect, using your mobile plan</small></span>
                </a>
                <button class="btn btn-link" t-on-click="this.props.close">Cancel</button>
            </div>
        </Dialog>`

    get title() {
        return _t("Call using")
    }

    pick(method) {
        this.props.selected(method)
        this.props.close()
    }
}

export function mobileDialer() {
    return window.matchMedia("(max-width: 767px), (pointer: coarse)").matches
}

export async function chooseCallingDevice(dialog, phone, methods, orm) {
    const number = String(phone).replace(/[\s().-]/g, "")
    let native = ""
    if (mobileDialer() && /^\+?[0-9]{6,15}$/.test(number)) {
        // Bare digits can name a PBX route even when they look like a full
        // mobile number. Never give those extensions to the cellular dialer.
        if (number.startsWith("+") || await orm.call("connect.user", "telnyx_mobile_dial_allowed", [number])) {
            native = "tel:" + number
        }
    }
    return new Promise(resolve => {
        dialog.add(CallingDevice, {phone: String(phone), methods, native, selected: resolve}, {
            onClose: () => resolve(null),
        })
    })
}
