/** @odoo-module **/
import {registry} from "@web/core/registry"
import {PhoneSysTray} from "@connect_infobip/components/phone/tray/tray"
import {Phone} from "@connect_infobip/components/phone/phone/phone"
import { ConnectEventBus as EventBus } from "@connect/utils/event_bus";

const { Component } = owl;
const { onMounted } = owl.hooks;
const { xml } = owl.tags;
const serviceRegistry = registry.category("services")
const sysTrayRegistry = registry.category("systray")
const mainComponents = registry.category("main_components")

// Odoo 15 reads the main components once, when the web client starts.
// This empty host is there in time and shows the phone when the token arrives.
export class PhoneHost extends Component {
    static template = xml`<div><Phone t-if="phone" bus="phone.bus" token_data="phone.token_data"/></div>`
    static components = {Phone}
    static props = {ready: Promise}

    setup() {
        this.phone = null
        onMounted(() => this.props.ready.then((phone) => {
            this.phone = phone
            if (phone) this.render()
        }))
    }
}

export const phoneService = {
    dependencies: ["orm"],
    start(env, {orm}) {
        const pathname = document.location.pathname
        if (!pathname.startsWith("/web")) {
            console.log(`[Phone] Doesn't work on path: ${pathname}`)
            return
        }
        // Odoo waits for start() before showing the web client, and the token
        // comes from the Infobip API. Do not return the promise.
        const ready = orm.call('connect.user', 'get_infobip_client_token').then((token_data) => {
            if (token_data.token) {
                const bus = new EventBus()
                sysTrayRegistry.add('connectInfobipPhoneSysTray', {Component: PhoneSysTray, props: {bus}})
                return {bus, token_data}
            } else if (token_data.error) {
                console.warn(token_data.error)
            } else {
                console.log('Infobip Web Phone is not enabled for user.')
            }
        }).catch((error) => console.warn('Infobip Web Phone could not start:', error))
        mainComponents.add('connectInfobipPhone', {Component: PhoneHost, props: {ready}})
    }
}
serviceRegistry.add("ConnectInfobipPhoneService", phoneService)
