/** @odoo-module **/
"use strict"
const { Component } = owl;
const { useState } = owl.hooks;
const { onMounted } = owl.hooks;
const { onWillUnmount } = owl.hooks;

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
