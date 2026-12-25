/** @odoo-module **/
const { Component } = owl;

export class ConnectActiveCallsTray extends Component {
    static template = 'connect_vonage.active_calls_tray'
    static props = {
        bus: Object,
    }

    _onClick() {
        this.props.bus.trigger('connect_active_calls_toggle_display')
    }
}

