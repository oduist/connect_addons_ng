/** @odoo-module **/
import {registry} from "@web/core/registry"
import {PhoneSysTray} from "@connect_voicetel/components/tray/tray"
import {Phone} from "@connect_voicetel/components/phone/phone"
import {EventBus} from "@odoo/owl"
import {user} from "@web/core/user"

const uid = user.userId

export const phoneService = {
    dependencies: ["orm"],
    async start(env, {orm}) {
        if (!await user.hasGroup('connect.group_user') &&
            !await user.hasGroup('connect.group_admin')) return

        const pathname = document.location.pathname
        if (pathname.includes("/odoo")) {
            const settings = await orm.call("connect.settings", "voicetel_get_phone_settings")
            if (!settings.phone_enabled) return
            const config = await orm.call('res.users', 'get_voicetel_sip_user_config', [uid])

            if (config && config.user_config) {
                let bus = new EventBus()
                // Module-specific keys: connect_asterisk registers its own
                // JsSIP phone as 'phoneSysTray' / 'mainPhone', and a
                // duplicate registry key throws at web client start.
                registry.category("systray").add('voicetelPhoneSysTray', {Component: PhoneSysTray, props: {bus}})
                registry.category("main_components").add('voicetelMainPhone', {Component: Phone, props: {bus}})
                // The phone field places calls through this bus, but only
                // for a user whose click-to-call provider is VoiceTel.
                return settings.originate ? bus : null
            }
        } else {
            console.log(`[Phone] Doesn't work on path: ${pathname}`)
        }
    }
}
registry.category("services").add("connect_voicetel_phone", phoneService)
