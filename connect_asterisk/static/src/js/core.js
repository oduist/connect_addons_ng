/** @odoo-module **/
import {registry} from "@web/core/registry"
import {PhoneSysTray} from "@connect_asterisk/components/tray/tray"
import {Phone} from "@connect_asterisk/components/phone/phone"
import { ConnectEventBus as EventBus } from "@connect/utils/event_bus";
import {user} from "@connect/utils/client"

const uid = user.userId

export const phoneService = {
    dependencies: ["orm"],
    async start(env, services) {
        try {
            return await this.startPhone(services)
        } catch (e) {
            // A rejected service stops the whole web client from loading.
            console.error('[Phone] Failed to start:', e)
        }
    },
    async startPhone({orm}) {
        if (!await user.hasGroup('connect.group_user') &&
            !await user.hasGroup('connect.group_admin')) return

        const pathname = document.location.pathname
        if (pathname.startsWith("/web")) {
            const settings = await orm.call("connect.settings", "asterisk_get_phone_settings")
            if (!settings.phone_enabled) return
            const config = await orm.call('res.users', 'get_sip_user_config', [uid])

            if (config && config.user_config) {
                let bus = new EventBus()
                // Other providers register phones too. A shared key would throw here
                // and stop the whole web client from starting.
                registry.category("systray").add('connect_asterisk.tray', {Component: PhoneSysTray, props: {bus}})
                registry.category("main_components").add('connect_asterisk.phone', {Component: Phone, props: {bus}})
                return settings.originate ? bus : null
            }
        } else {
            console.log(`[Phone] Doesn't work on path: ${pathname}`)
        }
    }
}
registry.category("services").add("connect_asterisk_phone", phoneService)
