/** @odoo-module **/

import {subscribe} from "@connect/services/active_calls/bus"
import {registry} from "@web/core/registry"
import {session as connectSession} from "@web/session"

const {markup} = owl

var personal_channel = 'connect_actions_' + connectSession.uid
var common_channel = 'connect_actions'

export const pbxActionService = {
    dependencies: ["action", "notification", 'bus_service'],

    start(env, {action, notification, bus_service}) {
        // These adapters already subscribe to the same provider-neutral
        // Connect channels. All services are registered before startup.
        const services = registry.category("services")
        if (["connectActionService", "connectInfobipActionService", "connectVonageActionService"]
            .some(name => services.contains(name))) return
        this.routerBus = env.bus
        this.action = action
        this.notification = notification

        bus_service.addChannel(personal_channel)
        bus_service.addChannel(common_channel)
        subscribe(bus_service, "connect_notify", (action) => this.connect_handle_notify(action))
        subscribe(bus_service, "reload_view", (action) => this.connect_handle_reload_view(action))
    },

    connect_handle_reload_view: function (message) {
        if (!this.action || !this.action.currentController) return
        const action = this.action.currentController.action
        if (action.res_model === message.model) {
            this.routerBus.trigger("ROUTE_CHANGE")
        }
    },

    connect_handle_notify: function ({title, message, sticky, warning}) {
        if (warning === true)
            this.notification.add(markup(message), {title, sticky, type: 'danger'})
        else
            this.notification.add(markup(message), {title, sticky, type: 'info'})
    },
}

registry.category("services").add("connectTelnyxActionService", pbxActionService)