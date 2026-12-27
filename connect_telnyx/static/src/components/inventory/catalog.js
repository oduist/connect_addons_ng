/** @odoo-module **/

import { Component, onWillStart, proxy, usePlugin, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry"
import { useService } from "@web/core/utils/hooks"
import { _t } from "@web/core/l10n/translation"
import { ActionPlugin } from "@web/webclient/actions/action_plugin";

export class NumberCatalog extends Component {
    static template = "connect_telnyx.NumberCatalog"
    props = useProps()

    setup() {
        this.orm = useService("orm")
        this.action = usePlugin(ActionPlugin)
        this.state = proxy({
            info: null, country: "", kind: "local", area: "", starts: "", ends: "", consecutive: "1",
            voice: true, sms: false, reservable: false, offers: [], cart: [], searched: false,
            busy: false, error: "", special: false, quantity: "1", comments: "",
        })
        onWillStart(() => this.info())
    }

    async work(fn) {
        if (this.state.busy) return
        this.state.busy = true
        this.state.error = ""
        try {
            await fn()
        } catch (e) {
            this.state.error = e.data?.message || _t("Could not check the Telnyx catalog.")
        } finally {
            this.state.busy = false
        }
    }

    info(country = false) {
        return this.work(async () => {
            const info = await this.orm.call("connect.settings", "telnyx_catalog_info", [country])
            this.state.info = info
            this.state.country = info.country
            this.reset(Object.keys(info.coverage)[0] || "local")
        })
    }

    async changeCountry(event) {
        const select = event.target
        await this.info(select.value)
        // A failed RPC leaves the option bindings unchanged, so Owl will not reset the DOM.
        select.value = this.state.country
    }

    reset(kind) {
        Object.assign(this.state, {kind, offers: [], cart: [], searched: false, special: false,
            area: "", starts: "", ends: "", consecutive: "1", comments: ""})
    }

    get features() { return ["voice", "sms"].filter(key => this.state[key]) }
    get caps() { return this.state.info?.coverage[this.state.kind] || [] }
    get incomplete() {
        const cart = this.state.cart
        return cart.some(row => !row.currency || row.upfront === false || row.monthly === false ||
            row.currency !== cart[0].currency)
    }
    cost(value, currency) {
        if (value === false || !currency) return _t("Unavailable")
        return Number(value).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 12 }) + " " + currency
    }
    total(key) {
        if (this.incomplete || !this.state.cart.length) return "—"
        return this.cost(this.state.cart.reduce((a, r) => a + Number(r[key]), 0), this.state.cart[0].currency)
    }
    selected(phone) { return this.state.cart.some(row => row.phone === phone) }
    toggle(row) {
        const cart = this.state.cart
        if (this.selected(row.phone)) this.state.cart = cart.filter(r => r.phone !== row.phone)
        else if (cart.length < 10) cart.push(row)
    }
    search() {
        return this.work(async () => {
            const s = this.state
            s.searched = false
            s.offers = []
            s.special = false
            s.offers = await this.orm.call("connect.settings", "telnyx_catalog_search",
                [s.country, s.kind, s.starts.trim(), s.ends.trim(), s.area.trim(), this.features,
                    Number(s.consecutive), s.reservable])
            s.searched = true
        })
    }
    order(special = false) {
        return this.work(async () => {
            const s = this.state
            const args = special ? [s.country, s.kind, Number(s.quantity), s.area, this.features, s.comments] :
                [s.country, s.kind, s.cart.map(r => r.phone)]
            const action = await this.orm.call("connect.telnyx.number.order", special ? "create_request" : "create_cart", args)
            await this.action.doAction(action)
        })
    }
}
registry.category("actions").add("connect_telnyx.number_catalog", NumberCatalog)
