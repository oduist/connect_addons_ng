/** @odoo-module **/

import {useService} from "@web/core/utils/hooks"
import { Component, onWillStart, proxy, t, usePlugin, useProps } from "@odoo/owl";
import {user} from "@web/core/user"
import { ActionManagerPlugin } from "@web/webclient/actions/action_plugin";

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
        this.action = usePlugin(ActionManagerPlugin)
        this.user = uid
        this.state = proxy({
            favorites: null,
        })

        onWillStart(async () => {
            this.getFavorites()
        })
    }

    getFavorites() {
        const fields = [
            "id",
            "name",
            "partner",
            "user",
            "phone_number",
        ]

        this.orm.searchRead("connect.favorite", [], fields, {limit: 30}).then((records) => {
            this.state.favorites = records
        })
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
