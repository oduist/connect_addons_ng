/** @odoo-module **/
"use strict"
import {Component, useState, onMounted, onWillUnmount} from "@odoo/owl"

export class LivekitPhoneSysTray extends Component {
    static template = 'connect_livekit.menu'
    static props = {
        bus: Object,
    }

    setup() {
        this.state = useState({
            inCall: Boolean(this.props.bus.inCall),
        })
        const onState = ({detail}) => {
            this.state.inCall = detail.inCall
        }
        onMounted(() => this.props.bus.addEventListener('busLivekitTrayState', onState))
        onWillUnmount(() => this.props.bus.removeEventListener('busLivekitTrayState', onState))
    }

    _onClick() {
        this.props.bus.trigger('busLivekitPhoneToggle')
    }
}
