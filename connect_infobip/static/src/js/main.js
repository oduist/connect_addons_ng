/** @odoo-module **/
import {registry} from "@web/core/registry"
import {PhoneSysTray} from "@connect_infobip/components/phone/tray/tray"
import {Phone} from "@connect_infobip/components/phone/phone/phone"
import {user} from "@web/core/user"

const uid = user.userId
const serviceRegistry = registry.category("services")
const sysTrayRegistry = registry.category("systray")
const mainComponents = registry.category("main_components")
import {EventBus} from "@odoo/owl"

export const phoneService = {
    dependencies: ["orm"],
    start(env, {orm}) {
        const pathname = document.location.pathname
        if (!pathname.includes("/odoo")) {
            console.log(`[Phone] Doesn't work on path: ${pathname}`)
            return
        }
        // Odoo waits for start() before showing the web client, and the token
        // comes from the Infobip API. Add the phone when the token arrives.
        orm.call('connect.user', 'get_infobip_client_token').then((token_data) => {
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