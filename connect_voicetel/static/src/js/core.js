/** @odoo-module **/
import {registry} from "@web/core/registry"
import {PhoneSysTray} from "@connect_voicetel/components/tray/tray"
import {Phone} from "@connect_voicetel/components/phone/phone"
import {EventBus} from "@odoo/owl"
import {session as connectSession} from "@web/session"

const uid = connectSession.uid

export const phoneService = {
    dependencies: ["orm", "user"],
    async start(env, {orm, user}) {
        if (!await user.hasGroup('connect.group_user') &&
            !await user.hasGroup('connect.group_admin')) return

        const pathname = document.location.pathname
        if (pathname.includes("/web")) {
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
