/** @odoo-module **/
import {registry} from "@web/core/registry"
import {PhoneSysTray} from "@connect_twilio/components/phone/tray/tray"
import {Phone} from "@connect_twilio/components/phone/phone/phone"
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
            const token_data = await orm.call('connect.user', 'get_client_token')
            if (token_data.token) {
                let bus = new EventBus()
                sysTrayRegistry.add('connectPhoneSysTray', {Component: PhoneSysTray, props: {bus}})
                mainComponents.add('connectPhone', {Component: Phone, props: {bus, token_data}})
            }
            else if (token_data.error) {
                console.warn('[Connect Phone] Could not start the phone. Check the Twilio credentials and application.')
            }
            else {
                console.log('Twilio Web Phone is not enabled for user.')
            }
        } else {
            console.log('[Connect Phone] Phone is unavailable on this page.')
        }
    }
}
serviceRegistry.add("ConnectPhoneService", phoneService)