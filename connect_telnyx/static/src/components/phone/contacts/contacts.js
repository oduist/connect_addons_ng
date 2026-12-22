/** @odoo-module **/

import {useService} from "@web/core/utils/hooks"
import {setFocus} from "@connect_telnyx/js/utils"
import { Component, onWillStart, proxy, signal, t, usePlugin, useProps } from "@odoo/owl";
import { ActionManagerPlugin } from "@web/webclient/actions/action_plugin";

const searching = {
    all: 'all',
    extensions: 'extensions',
    partners: 'partners',
}

export class Contacts extends Component {
    static template = 'connect_telnyx.contacts'
    props = useProps({
        bus: t.object(),
        isTransfer: t.boolean().optional(),
        isContact: t.boolean().optional(),
        isForward: t.boolean().optional(),
        contactSearch: t.string().optional(),
    })

    constructor() {
        super(...arguments)
        const {bus, isTransfer = false, isForward = false, isContact = false, contactSearch = 'all'} = this.props
        this.bus = bus
        this.isTransfer = isTransfer
        this.isForward = isForward
        this.isContact = isContact
        this.contactSearch = contactSearch
        this.searchQuery = ''
        this.users = []
    }

    setup(props) {
        super.setup()
        this.orm = useService('orm')
        this.action = usePlugin(ActionManagerPlugin)
        this.contactInput = signal.ref()
        this.state = proxy({
            isContactMode: false,
            partners: [],
            users: this.users,
        })

        onWillStart(async () => {
            this.bus.addEventListener('busContactSetState', ({detail}) => this._busContactSetState(detail))
            this.bus.addEventListener('busContactSearchQuery', ({detail}) => this._busContactSearchQuery(detail))
        })
    }

    _busContactSetState({isTransfer = false, isForward = false, isContact = false, isContactMode = false}) {
        this.state.isContactMode = isContactMode
        this.isTransfer = isTransfer
        this.isContact = isContact
        this.isForward = isForward
        this.state.partners = []
        this.state.users = []
        this.searchQuery = ''
        this.revision = (this.revision || 0) + 1
        if (this.contactInput()) {
            this.contactInput().value = ''
            setFocus(this.contactInput())
        }
    }

    _busContactSearchQuery(detail) {
        this._contactSearchQuery(detail)
    }

    _onSearchContact(ev) {
        if (ev.key === "Enter") {
            this._contactCall()
        } else {
            this._contactSearchQuery({searchQuery: ev.target.value})
        }
    }

    _onClickClearSearchContact(ev) {
        this._contactSearchQuery({searchQuery: ''})
        this.contactInput().value = ''
        setFocus(this.contactInput())
    }

    async _contactSearchQuery({searchQuery = '', country = ''}) {
        this.searchQuery = searchQuery
        const revision = this.revision = (this.revision || 0) + 1
        this.state.users = []
        this.state.partners = []
        if (!searchQuery) return
        if (this.isForward) {
            const [users, partners] = await Promise.all([
                this.orm.call('connect.user', 'telnyx_transfer_directory', [searchQuery]),
                this.orm.call('connect.user', 'telnyx_transfer_contacts', [searchQuery]),
            ])
            if (revision !== this.revision || !this.isForward) return
            this.state.users = users.filter(r => r.exten_number).map(r => ({...r, user: [r.user_id]}))
            this.state.partners = partners
            return
        }
        const data = await this.orm.call('connect.user', 'telnyx_directory', [searchQuery, country])
        if (revision !== this.revision) return
        if (this.contactSearch !== searching.partners) this.state.users = data.users
        if (this.contactSearch !== searching.extensions) this.state.partners = data.partners
        this.bus.trigger('busTelnyxNormalized', {query: searchQuery, country, number: data.normalized})
    }

    _contactCall() {
        let phoneNumber
        if (this.state.partners.length + this.state.users.length === 1) {
            if (this.state.partners.length) {
                const contact = this.state.partners[0]
                phoneNumber = contact.phone_sanitized
            } else {
                phoneNumber = this.state.users[0].exten_number
            }
        } else {
            phoneNumber = this.searchQuery
        }

        if (this.isTransfer) {
            this._onClickMakeTransfer(phoneNumber)
        } else if (this.isContact) {
            this._onClickMakeCall(phoneNumber)
        } else if (this.isForward) {
            this._onClickMakeForward(phoneNumber)
        }
    }

    _showCard(partner) {
        this.bus.trigger('busTelnyxCard', {number: partner.phone_sanitized, partner: partner.id})
    }

    _onClickMakeCall(phoneNumber) {
        this.bus.trigger('busPhoneMakeCall', {phone: phoneNumber})
    }

    _onClickMakeTransfer(phoneNumber) {
        this.bus.trigger('busPhoneMakeTransfer', phoneNumber)
    }

    _onClickMakeForward(phoneNumber) {
        this.bus.trigger('busPhoneMakeForward', phoneNumber)
    }

    _openPartner(id) {
        this.action.doAction({
            res_id: id,
            res_model: "res.partner",
            target: 'new',
            type: 'ir.actions.act_window',
            views: [[false, 'form']],
        })
    }
}