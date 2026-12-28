/** @odoo-module **/
import {registry} from "@web/core/registry"
import {PhoneSysTray} from "@connect_infobip/components/phone/tray/tray"
import {Phone} from "@connect_infobip/components/phone/phone/phone"
import {session as connectSession} from "@web/session"

const uid = connectSession.uid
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
        // The main components container misses entries added while the web client mounts.
        const webClientReady = new Promise((resolve) => {
            env.bus.addEventListener("WEB_CLIENT_READY", resolve, {once: true})
        })
        const token = orm.call('connect.user', 'get_infobip_client_token')
        Promise.all([token, webClientReady]).then(([token_data]) => {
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