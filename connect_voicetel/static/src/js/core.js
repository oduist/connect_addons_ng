/** @odoo-module **/
import {registry} from "@web/core/registry"
import {PhoneSysTray} from "@connect_voicetel/components/tray/tray"
import {Phone} from "@connect_voicetel/components/phone/phone"
import { ConnectEventBus as EventBus } from "@connect/utils/event_bus";
import {user} from "@connect/utils/client"

const uid = user.userId

export const phoneService = {
    dependencies: ["orm"],
    async start(env, {orm}) {
        if (!await user.hasGroup('connect.group_user') &&
            !await user.hasGroup('connect.group_admin')) return

        const pathname = document.location.pathname
        if (pathname.startsWith("/web")) {
            const settings = await orm.call("connect.settings", "voicetel_get_phone_settings")
            if (!settings.phone_enabled) return
            const config = await orm.call('res.users', 'get_voicetel_sip_user_config', [uid])

            if (config && config.user_config) {
                let bus = new EventBus()
                registry.category("systray").add('phoneSysTray', {Component: PhoneSysTray, props: {bus}})
                registry.category("main_components").add('mainPhone', {Component: Phone, props: {bus}})
            }
        } else {
            console.log(`[Phone] Doesn't work on path: ${pathname}`)
        }
    }
}
registry.category("services").add("connect_voicetel_phone", phoneService)
