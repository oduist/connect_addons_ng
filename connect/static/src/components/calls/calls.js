/** @odoo-module **/

import {onDestroyed, useService} from "@web/core/utils/hooks"
import {deserializeDateTime, formatDateTime} from "@web/core/l10n/dates"
const { Component } = owl;
const { useState } = owl.hooks;
const { onWillStart } = owl.hooks;
import {user} from "@connect/utils/client"
import {callPeer} from "./call_peer"

const uid = user.userId
// OWL 1 has no status() helper.
const OWL_DESTROYED = 5

class CallDetail extends Component {
    static template = 'connect.call_detail'
    static props = {
        call: Object
    }

    setup() {
        super.setup()
        // OWL 1 calls setup() from the Component constructor, so keep everything here.
        this.state = useState({
            call: this.props.call,
        })
        this.orm = useService('orm')
        this.action = useService('action')

        onWillStart(async () => {
            this.getCall(this.state.call.id)
        })
    }

    async getCall(id) {
        const [call] = await this.orm.call("connect.call", "get_widget_calls",
            [[["id", "=", id]], 1], {fields: ["duration_human"]})
        // The call can be deleted or reassigned while its details are open.
        if (call) {
            this.state.call = call
        }
    }

    getPeer(call) {
        return callPeer(call, uid)
    }

    async _createPartner() {
        const call = this.state.call
        const context = {connect_call_id: call.id}
        if (call.has_contact_number) {
            const phone = this.getPeer(call).number
            context.default_phone = phone
            context.default_name = `Partner ${phone}`
        }
        this.action.doAction({
            context,
            res_model: 'res.partner',
            target: 'new',
            type: 'ir.actions.act_window',
            views: [[false, 'form']],
        }, {
            // Show the new contact instead of offering to create it again.
            onClose: () => {
                if (this.__owl__.status !== OWL_DESTROYED) {
                    return this.getCall(call.id)
                }
            },
        })
    }

    async _openPartner() {
        await this.getCall(this.state.call.id)
        if (this.state.call.partner) {
            this.action.doAction({
                res_id: this.state.call.partner[0],
                res_model: "res.partner",
                target: 'new',
                type: 'ir.actions.act_window',
                views: [[false, 'form']],
            })
        }
    }

    _OpenInCallHistory() {
        this.action.doAction({
            res_id: this.state.call.id,
            res_model: 'connect.call',
            target: 'new',
            type: 'ir.actions.act_window',
            views: [[false, 'form']],
        })
    }
}

export class Calls extends Component {
    static template = 'connect.calls'
    static props = {
        bus: Object,
    }
    static components = {CallDetail}

    setup() {
        super.setup()
        // OWL 1 calls setup() from the Component constructor, so keep everything here.
        this.bus = this.props.bus
        this.orm = useService('orm')
        this.action = useService('action')
        this.notification = useService('notification')
        this.user = uid
        this.favorites = []
        this.state = useState({
            calls: [],
            call: null,
        })

        const onGetCalls = () => this._getCalls()
        const onGetFavorites = () => this._getFavorites()
        this.props.bus.addEventListener('busCallsGetCalls', onGetCalls)
        this.props.bus.addEventListener('busCallsGetFavorites', onGetFavorites)
        onDestroyed(() => {
            this.props.bus.removeEventListener('busCallsGetCalls', onGetCalls)
            this.props.bus.removeEventListener('busCallsGetFavorites', onGetFavorites)
        })

        onWillStart(async () => {
            this._getFavorites()
        })
    }

    getPeer(call) {
        return callPeer(call, this.user)
    }

    async _getCalls() {
        this.state.calls = []
        const domain = ["|", ["caller_user", "=", this.user], ["called_users", "=", this.user]]
        const records = await this.orm.call("connect.call", "get_widget_calls", [domain, 20])
        for (const item of records) {
            item.favorite = this.favorites.includes(this.getPeer(item).number)
            item.started_at = formatDateTime(deserializeDateTime(item.started_at), {showSeconds: true})
        }
        this.state.calls = records

    }

    async _getFavorites() {
        this.favorites = []
        const favorites = await this.orm.searchRead('connect.favorite', [], ['phone_number'])
        favorites.forEach((el) => this.favorites.push(el.phone_number))
        this.state.calls.forEach(item => {
            item.favorite = this.favorites.includes(this.getPeer(item).number)
        })
    }

    _onClickContactCall(phoneNumber) {
        this.bus.trigger('busPhoneMakeCall', {phone: phoneNumber})
    }

    async _onClickFavorite(call) {
        const peer = this.getPeer(call)
        const kwargs = {phone_number: peer.number}
        if (call.partner) {
            kwargs.partner = call.partner[0]
        } else if (peer.user) {
            kwargs.user = peer.user[0]
        } else {
            kwargs.name = peer.number
        }

        const domain = [["phone_number", "=", kwargs.phone_number]]
        const getFavorite = await this.orm.search('connect.favorite', domain)

        if (getFavorite.length === 0) {
            await this.orm.create('connect.favorite', [kwargs])
            await this._getFavorites()
            this.notification.add('Added to Favorite!', {title: 'Phone', type: 'info'})
        } else {
            await this.orm.unlink("connect.favorite", getFavorite, {})
            await this._getFavorites()
            this.notification.add('Removed from Favorite!', {title: 'Phone', type: 'info'})
        }
    }

    _open_detail(call) {
        this.state.call = call
    }

    _close_call_detail() {
        this.state.call = null
        this._getCalls()
    }
}
