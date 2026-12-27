/** @odoo-module **/

import { Component, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useBus, useService } from "@web/core/utils/hooks";
import { Copilot } from "@connect_copilot/panel";

class PhoneCopilot extends Component {
    static template = "connect_copilot_freeswitch.PhoneCopilot";
    static components = { Copilot };
    static props = {};

    setup() {
        const phone = useService("connect_freeswitch.phone");
        this.state = useState({ leg: "" });
        if (phone.enabled && phone.config.copilot) {
            const update = () => {
                const client = phone.vertoClient;
                this.state.leg = client?.callState === "active" ? client.getCallId() : "";
            };
            update();
            useBus(phone.bus, "phoneCallStateChanged", update);
        }
    }
}

registry.category("main_components").add("connect_copilot_freeswitch.PhoneCopilot", {
    Component: PhoneCopilot,
});
