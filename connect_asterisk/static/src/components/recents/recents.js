/** @odoo-module **/

import {useService} from "@web/core/utils/hooks"
import {deserializeDateTime} from "@web/core/l10n/dates"
const { Component } = owl;
const { useState } = owl.hooks;
const { onWillStart } = owl.hooks;
import { onDestroyed as onWillDestroy } from "@web/core/utils/hooks";
import {user} from "@connect/utils/client"
import {contactInitial, contactTone, shownNumber} from "@connect_asterisk/js/utils"

const uid = user.userId

const OUTCOMES = {
    'no-answer': {incoming: 'Missed', outgoing: 'No answer'},
    'noanswer': {incoming: 'Missed', outgoing: 'No answer'},
    'busy': {incoming: 'Declined', outgoing: 'Busy'},
    'rejected': {incoming: 'Declined', outgoing: 'Declined'},
    'canceled': {incoming: 'Missed', outgoing: 'Cancelled'},
    'failed': {incoming: 'Failed', outgoing: 'Failed'},
}


export class Recents extends Component {
    static template = 'connect_asterisk.recents'
    static props = {
        bus: Object,
        isMasked: {type: Boolean, optional: true},
    }

    setup() {
        super.setup()
        this.bus = this.props.bus
        this.orm = useService('orm')
        this.action = useService('action')
        this.notification = useService('notification')
        this.user = uid
        this.favorites = []
        this.state = useState({
            calls: [],
            query: '',
        })

        // Bound once so they can be taken off again. This component is mounted
        // by t-if, so leaving the Recent tab destroys it -- and a listener left
        // behind on the bus fires into the dead instance the next time the tab
        // is opened, which surfaces as "Component is destroyed" from its orm
        // call. Registered here rather than in onWillStart so that a component
        // which never finishes starting still has something to remove.
        this._onBusGetCalls = () => this._getCalls()
        this._onBusGetFavorites = () => this._getFavorites()
        this.bus.addEventListener('busCallsGetCalls', this._onBusGetCalls)
        this.bus.addEventListener('busCallsGetFavorites', this._onBusGetFavorites)

        onWillDestroy(() => {
            this.bus.removeEventListener('busCallsGetCalls', this._onBusGetCalls)
            this.bus.removeEventListener('busCallsGetFavorites', this._onBusGetFavorites)
        })

        onWillStart(async () => {
            try {
                await this._getFavorites()
                await this._getCalls()
            } catch (e) {
                // Odoo removes the whole phone, and its call, when a part fails to start.
                console.error(e)
                this.notification.add('Could not load recent calls.', {title: 'Phone', type: 'warning'})
            }
        })
    }

    // ------------------------------------------------------------------ data

    async _getCalls() {
        const domain = ["|", ["caller_user", "=", this.user], ["called_users", "=", this.user]]
        // Sort by the same instant used for local day groups, including offline calls.
        const records = await this.orm.call(
            "connect.call", "get_widget_calls",
            [domain, 50, 0, 'started_at desc, id desc', ['status', 'duration_human']],
        )
        this.state.calls = records.map((call) => this._present(call))
    }

    async _getFavorites() {
        const favorites = await this.orm.searchRead('connect.favorite', [], ['phone_number'])
        this.favorites = favorites.map((el) => el.phone_number)
        this.state.calls.forEach((call) => {
            call.favorite = this.favorites.includes(call.number)
        })
    }

    /**
     * Fold one ledger row into the single line the list shows: who the call
     * was with, which way it went, whether it connected, and when.
     */
    _present(call) {
        const isIncoming = call.called_users[0] === this.user
        const number = isIncoming ? call.caller : call.called
        const peer = isIncoming
            ? (call.partner || call.caller_user)
            : (call.partner || (call.called_users.length ? call.called_users : false))

        let name = Array.isArray(peer) ? peer[1] : peer
        if (call.partner && name) {
            // Partner display names arrive as "Company, Contact"; the contact
            // is the part that identifies who was actually on the phone.
            const parts = name.split(',')
            name = parts[parts.length - 1].trim()
        }

        // The colleague on the other leg of an internal call, if there is one.
        // Both the avatar and a favourite made from this row need them, so it
        // is worked out once.
        const peerUserId = isIncoming
            ? (call.caller_user ? call.caller_user[0] : false)
            : (call.called_users.length ? call.called_users[0] : false)

        // false, not a placeholder image: the template falls back to a
        // coloured initial, because there is no default avatar file to point at.
        let avatar = false
        if (call.partner) {
            avatar = `/web/image?model=res.partner&field=avatar_128&id=${call.partner[0]}`
        } else if (peerUserId) {
            avatar = `/web/image?model=res.users&field=avatar_128&id=${peerUserId}`
        }

        const when = deserializeDateTime(call.started_at)
        const outcome = OUTCOMES[call.status]
        const connected = !outcome
        const side = isIncoming ? 'incoming' : 'outgoing'
        const outcomeLabel = connected
            ? (isIncoming ? 'Incoming' : 'Outgoing')
            : outcome[side]

        // A call can reach the ledger with neither a peer nor a number (a
        // misdialled empty call used to be able to do exactly that). Leave the
        // row readable rather than blank.
        // A colleague's extension stays readable, as on the call screen.
        const isColleague = !call.partner && peerUserId
        const shown = shownNumber(number, this.props.isMasked && !isColleague)
        const label = name || shown || 'Unknown'
        return {
            id: call.id,
            name: label,
            number,
            shown,
            avatar,
            initial: contactInitial(label),
            tone: contactTone(label),
            isIncoming,
            connected,
            outcome: outcomeLabel,
            duration: connected ? call.duration_human : '',
            partnerId: call.partner ? call.partner[0] : false,
            userId: peerUserId,
            favorite: this.favorites.includes(number),
            dayKey: when.toISODate(),
            dayLabel: this._dayLabel(when),
            time: when.toLocaleString({hour: '2-digit', minute: '2-digit'}),
        }
    }

    _dayLabel(date) {
        const current = luxon.DateTime.local().startOf("day")
        if (date.hasSame(current, 'day')) return 'Today'
        if (date.hasSame(current.minus({days: 1}), 'day')) return 'Yesterday'
        return date.toLocaleString({day: 'numeric', month: 'long'})
    }

    /**
     * The visible list, filtered by the search box and cut into day groups.
     * Calls arrive newest first, so the groups come out in that order too.
     */
    get days() {
        const query = this.state.query.trim().toLowerCase()
        const calls = query
            ? this.state.calls.filter((call) =>
                `${call.name} ${call.number}`.toLowerCase().includes(query))
            : this.state.calls

        const days = []
        let current = null
        for (const call of calls) {
            if (!current || current.key !== call.dayKey) {
                current = {key: call.dayKey, label: call.dayLabel, calls: []}
                days.push(current)
            }
            current.calls.push(call)
        }
        return days
    }

    // --------------------------------------------------------------- actions

    _onSearch(ev) {
        this.state.query = ev.target.value
    }

    _onClickCall(call) {
        if (!call.number) return
        this.bus.trigger('busPhoneMakeCall', {phone: call.number})
    }

    _onClickDetail(ev, call) {
        ev.stopPropagation()
        this.action.doAction({
            res_id: call.id,
            res_model: 'connect.call',
            target: 'new',
            type: 'ir.actions.act_window',
            views: [[false, 'form']],
        })
    }

    async _onClickFavorite(ev, call) {
        ev.stopPropagation()
        const existing = await this.orm.search(
            'connect.favorite', [["phone_number", "=", call.number]])
        if (existing.length) {
            await this.orm.unlink('connect.favorite', existing, {})
            this.notification.add('Removed from Favourites', {title: 'Phone', type: 'info'})
        } else {
            // Same precedence the list itself uses: the contact if there is
            // one, otherwise the colleague, and only then the bare number.
            // Dropping the colleague here would turn every starred internal
            // call into an anonymous extension in Favourites, which reads
            // from `user` for the name and the face.
            const values = {phone_number: call.number}
            if (call.partnerId) {
                values.partner = call.partnerId
            } else if (call.userId) {
                values.user = call.userId
            } else {
                values.name = call.number
            }
            // The Odoo 15 service creates one record and refuses a list.
            await this.orm.create('connect.favorite', values)
            this.notification.add('Added to Favourites', {title: 'Phone', type: 'info'})
        }
        await this._getFavorites()
        this.bus.trigger('busCallsGetFavorites')
    }
}
