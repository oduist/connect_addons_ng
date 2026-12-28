/** @odoo-module **/
import {session} from "@web/session"
import {registry} from "@web/core/registry"
import {PhoneSysTray} from "@connect_infobip/components/phone/tray/tray"
import {Phone} from "@connect_infobip/components/phone/phone/phone"

const uid = session.uid
const serviceRegistry = registry.category("services")
const sysTrayRegistry = registry.category("systray")
const mainComponents = registry.category("main_components")
import {EventBus} from "@odoo/owl"

export const phoneService = {
    dependencies: ["orm"],
    start(env, {orm}) {
        const pathname = document.location.pathname
        if (!pathname.includes("/web")) {
            console.log(`[Phone] Doesn't work on path: ${pathname}`)
            return
        }
        // Odoo waits for start() before showing the web client, and the token
        // comes from the Infobip API. Add the phone when the token arrives.
        // Odoo 17 ignores main components added while the web client mounts.
        const webClientReady = new Promise((resolve) =>
            env.bus.addEventListener("WEB_CLIENT_READY", resolve, {once: true}))
        orm.call('connect.user', 'get_infobip_client_token').then(async (token_data) => {
            await webClientReady
            if (token_data.token) {
                const bus = new EventBus()
                sysTrayRegistry.add('connectInfobipPhoneSysTray', {Component: PhoneSysTray, props: {bus}})
                mainComponents.add('connectInfobipPhone', {Component: Phone, props: {bus, token_data}})
            } else if (token_data.error) {
                console.warn(token_data.error)
            } else {
                console.log('Infobip Web Phone is not enabled for user.')
            }
        }).catch((error) => console.warn('Infobip Web Phone could not start:', error))
    }
}
serviceRegistry.add("ConnectInfobipPhoneService", phoneService)