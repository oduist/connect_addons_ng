/** @odoo-module **/
import {registry} from "@web/core/registry"
import {PhoneSysTray} from "@connect_vonage/components/phone/tray/tray"
import {Phone} from "@connect_vonage/components/phone/phone/phone"
import {user} from "@connect/utils/client"

const uid = user.userId
const serviceRegistry = registry.category("services")
const sysTrayRegistry = registry.category("systray")
const mainComponents = registry.category("main_components")
import { ConnectEventBus as EventBus } from "@connect/utils/event_bus";

export const phoneService = {
    dependencies: ["orm"],
    async start(env, {orm}) {
        const pathname = document.location.pathname
        if (pathname.startsWith("/web")) {
            const token_data = await orm.call('connect.user', 'vonage_get_client_token')
            if (token_data.token) {
                let bus = new EventBus()
                sysTrayRegistry.add('connectVonagePhoneSysTray', {Component: PhoneSysTray, props: {bus}})
                mainComponents.add('connectVonagePhone', {Component: Phone, props: {bus, token_data}})
            }
            else if (token_data.error) {
                console.warn(token_data.error)
            }
            else {
                console.log('Vonage Web Phone is not enabled for user.')
            }
        } else {
            console.log(`[Phone] Doesn't work on path: ${pathname}`)
        }
    }
}
serviceRegistry.add("ConnectVonagePhoneService", phoneService)
