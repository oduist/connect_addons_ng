/** @odoo-module **/

import {useService} from "@web/core/utils/hooks"
import { Component, onWillStart, proxy, t, usePlugin, useProps } from "@odoo/owl";
import {user} from "@web/core/user"
import { ActionPlugin } from "@web/webclient/actions/action_plugin";

const uid = user.userId

export class Favorites extends Component {
    static template = 'connect_telnyx.favorites'
    props = useProps({
        bus: t.object(),
    })

    constructor() {
        super(...arguments)
        this.bus = this.props.bus
    }

    setup() {
        super.setup()
        this.orm = useService('orm')
        this.action = usePlugin(ActionPlugin)
        this.user = uid
        this.state = proxy({
            favorites: null,
        })

        onWillStart(async () => {
            this.getFavorites()
        })
    }

    async getFavorites() {
        const fields = [
            "id",
            "name",
            "partner",
            "user",
            "phone_number",
        ]

        const records = await this.orm.searchRead("connect.favorite", [], fields)
        const partners = records.filter(record => record.partner).map(record => record.partner[0])
        if (partners.length) {
            // The display name also holds the parent company, and any name can contain a comma.
            // The favorites stay usable with their display names if this read fails.
            const rows = await this.orm.searchRead("res.partner", [["id", "in", partners]], ["name"],
                {context: {active_test: false}}).catch(() => [])
            const names = new Map(rows.map(row => [row.id, row.name]))
            for (const record of records) {
                if (record.partner) record.partnerName = names.get(record.partner[0]) || record.partner[1]
            }
        }
        this.state.favorites = records
    }

    _onClickContactCall(phone_number) {
        this.bus.trigger('busPhoneMakeCall', {phone: phone_number})
    }

    _onClickRemoveFavorite(ev, id) {
        ev.stopPropagation()
        this.orm.unlink("connect.favorite", [id], {}).then(() => {
            this.getFavorites()
            this.bus.trigger('busCallsGetFavorites')
        })

    }
}
