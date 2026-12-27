/** @odoo-module **/

const { Component } = owl;
import { useEffect } from "@web/core/utils/hooks";
const { useState } = owl.hooks;
const { xml } = owl.tags;
import { registry } from "@web/core/registry"
import { useService } from "@web/core/utils/hooks"
import { standardFieldProps, registerField } from "@connect/utils/fields"

class DeviceQR extends Component {
    static props = { ...standardFieldProps }
    static template = xml`
        <section class="d-flex flex-wrap gap-4 align-items-center" aria-label="Connect a phone">
            <t t-if="props.record.data.state === 'pending'">
                <p>Connecting to Telnyx. If this takes more than a minute, check the reference before revoking.</p>
            </t>
            <t t-elif="timer.seconds &amp;&amp; props.record.data[props.name]">
                <img width="288" class="img-fluid" alt="Single-use Linphone setup code"
                     t-att-src="'data:image/png;base64,' + props.record.data[props.name]"/>
                <div>
                    <h3>Set up Linphone</h3>
                    <ol class="ps-3">
                        <li>Open an empty Linphone profile on this phone.</li>
                        <li>Choose QR code login and scan this code in person.</li>
                        <li>Check that Linphone registers, then place a test call.</li>
                    </ol>
                    <strong>Seconds left</strong> <t t-esc="timer.seconds"/>
                    <p class="text-muted">Anyone with the code can connect one phone. Keep it private.</p>
                </div>
            </t>
            <p t-else="" class="text-warning">This invitation is no longer available. Replace the QR code to try again.</p>
        </section>`

    setup() {
        this.orm = useService("orm")
        this.timer = useState({seconds: 0})
        useEffect((id, state, expiry) => {
            if (!id || !["invited", "pending"].includes(state)) {
                return
            }
            const tick = () => {
                this.timer.seconds = Math.max(0, Math.ceil(((expiry || 0) - Date.now()) / 1000))
            }
            tick()
            let stopped = false
            let checking = false
            const countdown = setInterval(tick, 1000)
            const refresh = setInterval(async () => {
                if (checking || stopped || (state === "invited" && !this.timer.seconds)) {
                    return
                }
                checking = true
                try {
                    const [device] = await this.orm.read("connect.telnyx.device", [id], ["state"])
                    if (!stopped && device?.state !== state) {
                        await this.props.record.load()
                    }
                } catch {
                    // Keep polling. A failed check must not open an error dialog every three seconds.
                } finally {
                    checking = false
                }
            }, 3000)
            return () => {
                stopped = true
                clearInterval(countdown)
                clearInterval(refresh)
            }
        }, () => [this.props.record.resId, this.props.record.data.state, this.props.record.data.expires_at?.valueOf()])
    }
}
registerField("telnyx_device_qr", {component: DeviceQR, supportedTypes: ["char"]})
