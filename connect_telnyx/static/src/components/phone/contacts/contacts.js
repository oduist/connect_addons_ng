/** @odoo-module **/

import {useService} from "@web/core/utils/hooks"
import {setFocus} from "@connect_telnyx/js/utils"
import {Component, useState, useRef, onWillStart} from "@odoo/owl"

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
        this.action = useService('action')
        this.contactInput = useRef('contact-input')
        this.state = useState({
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
        if (this.contactInput.el) {
            this.contactInput.el.value = ''
            setFocus(this.contactInput.el)
        }
    }

    _busContactSearchQuery({searchQuery = ''}) {
        this.searchQuery = searchQuery
        this.searchUser()
        this.searchPartner()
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
        this.contactInput.el.value = ''
        setFocus(this.contactInput.el)
    }

    _contactSearchQuery({searchQuery = ''}) {
        this.searchQuery = searchQuery
        this.searchUser()
        this.searchPartner()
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

    searchPartner() {
        if (this.isForward) {
            const query = this.searchQuery
            this.state.partners = []
            if (query.length >= 2) {
                this.orm.call('connect.user', 'telnyx_transfer_contacts', [query]).then(records => {
                    if (this.isForward && this.searchQuery === query) this.state.partners = records
                })
            }
            return
        }
        if (this.contactSearch !== searching.all && this.contactSearch !== searching.partners) return
        const self = this
        if (self.searchQuery) {
            self.orm.searchRead(
                "res.partner",
                [
                    '|', ['phone_mobile_search', '=ilike', `%${self.searchQuery}%`],
                    ['name', '=ilike', `%${self.searchQuery}%`],
                ],
                ['id', 'name', 'email', 'phone_sanitized'],
                {order: 'name asc', limit: 10}
            ).then((records) => {
                self.state.partners = records
            })
        } else {
            self.state.partners = []
        }
    }

    searchUser() {
        if (this.isForward) {
            const query = this.searchQuery
            this.state.users = []
            if (query) {
                this.orm.call('connect.user', 'telnyx_transfer_directory', [query]).then(records => {
                    if (this.isForward && this.searchQuery === query) {
                        this.state.users = records.filter(r => r.exten_number).map(
                            r => ({...r, user: [r.user_id]}))
                    }
                })
            }
            return
        }
        if (this.contactSearch !== searching.all && this.contactSearch !== searching.extensions) return
        const self = this
        if (self.searchQuery) {
            self.orm.searchRead(
                "connect.user",
                [
                    '|', ['telnyx_exten_number', '=ilike', `%${self.searchQuery}%`],
                    ['user', '=ilike', `%${self.searchQuery}%`]
                ],
                ['id', 'name', 'telnyx_exten_number', 'user'],
                {order: 'telnyx_exten_number asc', limit: 10}
            ).then((records) => {
                // Templates render user.exten_number; expose the provider field under the legacy key.
                records.forEach((r) => { r.exten_number = r.telnyx_exten_number })
                self.state.users = records
            })
        } else {
            self.state.users = []
        }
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