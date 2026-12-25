/** @odoo-module **/
import {registry} from "@web/core/registry"
import {PhoneSysTray} from "@connect_telnyx/components/phone/tray/tray"
import {Phone} from "@connect_telnyx/components/phone/phone/phone"
import {session as connectSession} from "@web/session"

const uid = connectSession.uid
const serviceRegistry = registry.category("services")
const sysTrayRegistry = registry.category("systray")
const mainComponents = registry.category("main_components")
import {EventBus} from "@odoo/owl"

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

export const phoneService = {
    dependencies: ["orm"],
    async start(env, {orm}) {
        const pathname = document.location.pathname
        if (pathname.includes("/web")) {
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
