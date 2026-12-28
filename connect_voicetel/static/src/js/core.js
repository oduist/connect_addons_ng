/** @odoo-module **/
import {registry} from "@web/core/registry"
import {PhoneSysTray} from "@connect_voicetel/components/tray/tray"
import {Phone} from "@connect_voicetel/components/phone/phone"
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
    /** The user's click-to-call provider, resolved as connect.settings does. */
    async originateProviders(orm) {
        const {originate_provider} = await orm.call(
            "connect.user", "fields_get", [["originate_provider"], ["selection"]])
        const installed = originate_provider.selection.map(([key]) => key)
        const [me] = await orm.searchRead(
            "connect.user", [["user", "=", uid]], ["originate_provider"], {limit: 1})
        const selected = me?.originate_provider || (installed.length === 1 && installed[0])
        return {installed, selected}
    },
    async startPhone({orm}) {
        if (!await user.hasGroup('connect.group_user') &&
            !await user.hasGroup('connect.group_admin')) return

        const pathname = document.location.pathname
        if (pathname.startsWith("/web")) {
            const settings = await orm.call("connect.settings", "voicetel_get_phone_settings")
            if (!settings.phone_enabled) return
            const config = await orm.call('res.users', 'get_voicetel_sip_user_config', [uid])

            if (config && config.user_config) {
                let bus = new EventBus()
                // Core returns one extension per colleague, perhaps another provider's.
                bus.hasOtherProviders = true
                // Other providers register phones too. A shared key would throw here
                // and stop the whole web client from starting.
                registry.category("systray").add('connect_voicetel.tray', {Component: PhoneSysTray, props: {bus}})
                registry.category("main_components").add('connect_voicetel.phone', {Component: Phone, props: {bus}})
                const providers = await this.originateProviders(orm)
                bus.hasOtherProviders = providers.installed.length > 1
                return providers.selected === 'voicetel' ? bus : null
            }
        } else {
            console.log(`[Phone] Doesn't work on path: ${pathname}`)
        }
    }
}
registry.category("services").add("connect_voicetel_phone", phoneService)
