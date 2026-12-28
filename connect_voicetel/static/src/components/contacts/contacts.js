/** @odoo-module **/

import {useService} from "@web/core/utils/hooks"
import {cleanDialled, setFocus, shownNumber} from "@connect_voicetel/js/utils"
const { Component } = owl;
const { useState } = owl.hooks;
const { useRef } = owl.hooks;
const { onWillStart } = owl.hooks;

const searching = {
    all: 'all',
    extensions: 'extensions',
    partners: 'partners',
}

export class Contacts extends Component {
    static template = 'connect_voicetel.contacts'
    static props = {
        bus: Object,
        isTransfer: {type: Boolean, optional: true},
        isContact: {type: Boolean, optional: true},
        isForward: {type: Boolean, optional: true},
        contactSearch: {type: String, optional: true},
        isMasked: {type: Boolean, optional: true},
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
    }

    setup(props) {
        super.setup()
        this.orm = useService('orm')
        this.action = useService('action')
        this.contactInput = useRef('contact-input')
        this.state = useState({
            isContactMode: false,
            partners: [],
            users: [],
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

    /** Pasted and dropped text arrives without a key event. */
    _onInputContact(ev) {
        this._contactSearchQuery({searchQuery: ev.target.value})
    }

    _onEnterContact(ev) {
        if (ev.key === "Enter") this._contactCall()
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
        const typed = cleanDialled(this.searchQuery)
        let phoneNumber
        if (this.state.partners.length + this.state.users.length === 1) {
            if (this.state.partners.length) {
                const contact = this.state.partners[0]
                phoneNumber = contact.phone_sanitized
            } else {
                phoneNumber = this.state.users[0].exten_number
            }
        }
        // A short number is an extension: "102" must not reach the only customer whose number contains it.
        if (/^\+?[0-9*#]+$/.test(typed) && (!phoneNumber || typed.length < 7)) phoneNumber = typed

        this._onClickContact(phoneNumber)
    }

    shownNumber(number) {
        return shownNumber(number, this.props.isMasked)
    }

    _onClickContact(phoneNumber) {
        if (!phoneNumber) return
        if (this.isForward) this._onClickMakeForward(phoneNumber)
        else if (this.isTransfer) this._onClickMakeTransfer(phoneNumber)
        else this._onClickMakeCall(phoneNumber)
    }

    searchPartner() {
        if (this.contactSearch !== searching.all && this.contactSearch !== searching.partners) return
        const self = this
        const query = self.searchQuery
        self.state.partners = []
        if (query) {
            self.orm.searchRead(
                "res.partner",
                [
                    ['phone_sanitized', '!=', false],
                    '|',
                    ['phone_mobile_search', '=ilike', `%${query}%`],
                    ['name', '=ilike', `%${query}%`],
                ],
                ['id', 'name', 'email', 'phone_sanitized'],
                {order: 'name asc', limit: 10}
            ).then((records) => {
                if (self.searchQuery === query) self.state.partners = records
            })
        }
    }

    /** The record rules hide other users, so the core directory looks them up. */
    async findColleagues(query) {
        let records = await this.orm.call("connect.user", "search_directory", [query, 10])
        if (this.bus.hasOtherProviders) {
            // The directory may return an extension that only another provider knows.
            records = await Promise.all(records.map(async (record) => {
                if (!record.exten_number) return record
                const found = await this.orm.call(
                    "connect.user", "get_user_by_exten_number", [record.exten_number])
                const isSame = found && found.id === record.id
                return {...record, exten_number: isSame && found.voicetel_exten_number}
            }))
        }
        return records.filter((record) => record.exten_number)
    }

    searchUser() {
        if (this.contactSearch !== searching.all && this.contactSearch !== searching.extensions) return
        const self = this
        const query = self.searchQuery
        self.state.users = []
        if (query) {
            self.findColleagues(query).then((records) => {
                if (self.searchQuery === query) self.state.users = records
            })
        }
    }

    _onClickMakeCall(phoneNumber) {
        this.bus.trigger('busPhoneMakeCall', {phone: phoneNumber})
    }

    _onClickMakeTransfer(phoneNumber) {
        this.bus.trigger('busPhoneMakeTransfer', cleanDialled(phoneNumber))
    }

    _onClickMakeForward(phoneNumber) {
        // The SIP domain only routes outside numbers written with "+".
        this.bus.trigger('busPhoneMakeForward', cleanDialled(phoneNumber))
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
