/** @odoo-module **/
import {registry} from "@web/core/registry"
import {ConnectActiveCallsTray} from "./active_calls_tray"
import {ConnectActiveCallsPopup} from "./active_calls_popup"
import { ConnectEventBus as EventBus } from "@connect/utils/event_bus";


export const ConnectActiveCallsService = {
    async start(env, {}) {
        let bus = new EventBus()
        registry.category("systray").add('vonageActiveCallsTray', {Component: ConnectActiveCallsTray, props: {bus}})
        registry.category("main_components").add('vonageActiveCallsPopup', {Component: ConnectActiveCallsPopup, props: {bus}})
    }
}

registry.category("services").add("connect_vonage_active_calls", ConnectActiveCallsService)
