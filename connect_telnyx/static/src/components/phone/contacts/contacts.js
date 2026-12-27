/** @odoo-module **/

import {useService} from "@web/core/utils/hooks"
import {_t} from "@web/core/l10n/translation"
import {setFocus} from "@connect_telnyx/js/utils"
const { Component } = owl;
const { useState } = owl.hooks;
const { useRef } = owl.hooks;
const { useExternalListener } = owl.hooks;

const searching = {
    all: 'all',
    extensions: 'extensions',
    partners: 'partners',
}

export class Contacts extends Component {
    static template = 'connect_telnyx.contacts'
    static props = {
        bus: Object,
        isTransfer: {type: Boolean, optional: true},
        isContact: {type: Boolean, optional: true},
        isForward: {type: Boolean, optional: true},
        contactSearch: {type: String, optional: true},
    }

    setup() {
        super.setup()
        // OWL 1 calls setup() from the Component constructor, so keep everything here.
        const {bus, isTransfer = false, isForward = false, isContact = false, contactSearch = 'all'} = this.props
        this.bus = bus
        this.isTransfer = isTransfer
        this.isForward = isForward
        this.isContact = isContact
        this.contactSearch = contactSearch
        this.searchQuery = ''
        this.users = []
        this.orm = useService('orm')
        this.action = useService('action')
        this.notification = useService('notification')
        this.contactInput = useRef('contact-input')
        this.state = useState({
            isContactMode: false,
            partners: [],
            users: this.users,
        })

        useExternalListener(this.bus, 'busContactSetState', ({detail}) => this._busContactSetState(detail))
        useExternalListener(this.bus, 'busContactSearchQuery', ({detail}) => this._busContactSearchQuery(detail))
    }

    _busContactSetState({isTransfer = false, isForward = false, isContact = false, isContactMode = false, restore = false}) {
        if (restore && this.isContact && this.state.isContactMode) return
        this.state.isContactMode = isContactMode
        this.isTransfer = isTransfer
        this.isContact = isContact
        this.isForward = isForward
        this.state.partners = []
        this.state.users = []
        this.searchQuery = ''
        this.revision = (this.revision || 0) + 1
        if (this.contactInput.el) {
            this.contactInput.el.value = ''
            setFocus(this.contactInput.el)
        }
    }

    _busContactSearchQuery(detail) {
        this._contactSearchQuery(detail)
    }

    _onSearchContact(ev) {
        if (ev.type === "input") return this._contactSearchQuery({searchQuery: ev.target.value})
        if (ev.key === "Enter" && !ev.isComposing && ev.target.value === this.searchQuery) {
            this._contactCall()
        }
    }

    _onClickClearSearchContact(ev) {
        this._contactSearchQuery({searchQuery: ''})
        this.contactInput.el.value = ''
        setFocus(this.contactInput.el)
    }

    async _contactSearchQuery({searchQuery = '', country = ''}) {
        this.searchQuery = searchQuery
        const revision = this.revision = (this.revision || 0) + 1
        this.state.users = []
        this.state.partners = []
        if (!searchQuery) return
        try {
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
        } catch {
            if (revision === this.revision) {
                this.notification.add(_t("Directory unavailable. Enter a number or try again."), {type: 'warning'})
            }
        }
    }

    _contactCall() {
        let phoneNumber
        // Both directories match substrings, including chargeable external contacts.
        const input = this.searchQuery.replace(/[().\s-]/g, "")
        const numeric = /^(?:\+\d{1,15}|\d{1,18})$/.test(input)
        if (!numeric && /^\+?\d+$/.test(input)) {
            this.notification.add(_t("Check the phone number."), {type: 'warning'})
            return
        }
        if (this.isForward && numeric) return this._onClickMakeForward(input)
        if (this.isContact && numeric) return this._onClickMakeCall(input)
        if (this.state.partners.length + this.state.users.length === 1) {
            if (this.state.partners.length) {
                const contact = this.state.partners[0]
                phoneNumber = contact.phone_sanitized
            } else {
                phoneNumber = this.state.users[0].exten_number
            }
        } else {
            phoneNumber = input
            if (!numeric) {
                this.notification.add(_t("Enter a number or choose a contact."), {type: 'info'})
                return
            }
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
