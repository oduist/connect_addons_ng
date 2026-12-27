/** @odoo-module **/
import {registry} from "@web/core/registry"
import {PhoneSysTray} from "@connect_telnyx/components/phone/tray/tray"
import {Phone} from "@connect_telnyx/components/phone/phone/phone"
import {user} from "@connect/utils/client"

const uid = user.userId
const serviceRegistry = registry.category("services")
const sysTrayRegistry = registry.category("systray")
const mainComponents = registry.category("main_components")
import { ConnectEventBus as EventBus } from "@connect/utils/event_bus";

export function isTelnyxStaleRequestError(error) {
    return Boolean(error && error.name === "StaleRequestError" &&
        error.message && error.message.startsWith("Stale request cancelled"))
}

export function telnyxStaleRequestErrorHandler(_env, error, originalError) {
    if (!error.unhandledRejectionEvent || !isTelnyxStaleRequestError(originalError)) {
        return false
    }
    error.unhandledRejectionEvent.preventDefault()
    return true
}

registry.category("error_handlers").add(
    "connectTelnyxStaleRequestErrorHandler",
    telnyxStaleRequestErrorHandler,
    {sequence: 96},
)

let started

export const phoneService = {
    dependencies: ["orm"],
    start(env, {orm}) {
        // Odoo 15 starts a service again if another one is registered while
        // this request is pending. A second phone would fail to register.
        started ||= this.startPhone(orm)
        return started
    },
    async startPhone(orm) {
        const pathname = document.location.pathname
        if (pathname.startsWith("/web")) {
            const token_data = await orm.call('connect.user', 'telnyx_phone_context')
            if (token_data.scope) {
                let bus = new EventBus()
                sysTrayRegistry.add('connectTelnyxPhoneSysTray', {Component: PhoneSysTray, props: {bus}})
                mainComponents.add('connectTelnyxPhone', {Component: Phone, props: {bus, token_data}})
            }
            else {
                console.log('Telnyx Web Phone is not enabled for user.')
            }
        } else {
            console.log(`[Phone] Doesn't work on path: ${pathname}`)
        }
    }
}
serviceRegistry.add("ConnectTelnyxPhoneService", phoneService)
