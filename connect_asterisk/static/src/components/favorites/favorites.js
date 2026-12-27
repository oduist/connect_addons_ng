/** @odoo-module **/

import {useService} from "@web/core/utils/hooks"
import {Component, onWillStart, proxy, t, useProps} from "@odoo/owl"
import {user} from "@web/core/user"
import {contactInitial, contactTone, shownNumber} from "@connect_asterisk/js/utils"

const uid = user.userId

export class Favorites extends Component {
    static template = 'connect_asterisk.favorites'
    props = useProps({
        bus: t.object(),
        isMasked: t.boolean().optional(),
    })

    constructor() {
        super(...arguments)
        this.bus = this.props.bus
    }

    setup() {
        super.setup()
        this.orm = useService('orm')
        this.action = useService('action')
        this.user = uid
        this.state = proxy({
            favorites: [],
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

    /** A colleague's extension stays readable, as on the call screen. */
    shownNumber(favorite) {
        const isColleague = favorite.user && !favorite.partner
        return shownNumber(favorite.phone_number, this.props.isMasked && !isColleague)
    }

    initial(text) {
        return contactInitial(text)
    }

    tone(text) {
        return contactTone(text)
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
