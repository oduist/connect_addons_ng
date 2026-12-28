/** @odoo-module **/
import {useService} from "@web/core/utils/hooks"

const {Component} = owl
const {useState} = owl.hooks

export class ConnectActiveCallsPopup extends Component {
    constructor() {
        super(...arguments)
        this.state = useState({
            isDisplay: false,
            calls: [],
        })
        this.hideTimer = null
        this.request = 0
    }

    setup() {
        this.orm = useService('orm')
        this.action = useService('action')
        this.props.bus.addEventListener('connect_active_calls_toggle_display', (ev) => this.toggleDisplay(ev))
    }

    async getCalls() {
        const request = ++this.request
        const domain = [["status", "=", "in-progress"]]
        const calls = await this.orm.call("connect.call", "get_widget_calls", [domain])
        // Ignore the reply if the list was closed or opened again meanwhile.
        if (request !== this.request) return
        this.state.calls = calls
        if (this.state.calls.length > 0) {
            this.setTimer(3000)
        } else {
            this.setTimer(600)
        }
    }

    setTimer(seconds) {
        const self = this
        clearTimeout(self.hideTimer)
        self.hideTimer = setTimeout(() => {
            self.state.isDisplay = false
        }, seconds)
    }

    async toggleDisplay() {
        this.state.isDisplay = !this.state.isDisplay
        if (this.state.isDisplay) {
            await this.getCalls()
        } else {
            this.request++
            clearTimeout(this.hideTimer)
        }
    }


    _OpenActiveCallForm(id) {
        this.action.doAction({
            res_id: id,
            res_model: 'connect.call',
            target: 'current',
            type: 'ir.actions.act_window',
            views: [[false, 'form']],
        })
    }

    // Odoo 15 / owl 1: inline handlers receive the event as last argument.
    _openPartnerForm(partner, ev) {
        if (partner) {
            ev.stopPropagation()
            this.action.doAction({
                res_id: partner[0],
                res_model: 'res.partner',
                target: 'current',
                type: 'ir.actions.act_window',
                views: [[false, 'form']],
            })
        }
    }

    _openReferenceForm(ref, ev) {
        if (ref) {
            ev.stopPropagation()
            let [res_model, res_id] = ref.split(',')
            res_id = parseInt(res_id)
            this.action.doAction({
                res_id,
                res_model,
                target: 'current',
                type: 'ir.actions.act_window',
                views: [[false, 'form']],
            })
        }
    }

    _onMouseOver(ev) {
        clearTimeout(this.hideTimer)
    }

    _onMouseOut(ev) {
        this.setTimer(1000)
    }

}
ConnectActiveCallsPopup.template = 'connect.active_calls_popup'
ConnectActiveCallsPopup.props = {
    bus: Object,
}
