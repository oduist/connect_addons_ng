/** @odoo-module **/

import {useService} from "@web/core/utils/hooks"
const { Component } = owl;
const { useState } = owl.hooks;
const { onWillStart } = owl.hooks;
import {user} from "@connect/utils/client"
import {contactInitial, contactTone} from "@connect_twilio/js/utils"

const uid = user.userId

export class Favorites extends Component {
    static template = 'connect_twilio.favorites'
    static props = {
        bus: Object,
        // The number the far end sees for calls this user places. Shown under
        // the grid, where "who am I calling as?" is the natural next question.
        callerId: {type: String, optional: true},
    }

    setup() {
        super.setup()
        // OWL 1 calls setup() from the Component constructor, so keep everything here.
        this.bus = this.props.bus
        this.orm = useService('orm')
        this.action = useService('action')
        this.user = uid
        this.state = useState({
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
