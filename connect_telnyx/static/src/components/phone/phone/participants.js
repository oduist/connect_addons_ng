/** @odoo-module **/

const { onMounted } = owl.hooks;
const { onWillUnmount } = owl.hooks;
const { useState } = owl.hooks;
import {Dialog} from "@web/core/dialog/dialog"
import {_t} from "@web/core/l10n/translation"
import {guestNumber} from "./hosted"

export class Participants extends Dialog {
    static bodyTemplate = "connect_telnyx.Participants"
    static footerTemplate = "connect_telnyx.ParticipantsFooter"
    static size = "modal-md"
    static props = {close: Function, perform: Function}

    setup() {
        super.setup()
        this.title = _t("Conference participants")
        this.state = useState({busy: false, roster: null, number: "", confirm: "", notice: "", error: ""})
        this.labels = {connected: _t("Connected"), connecting: _t("Calling"), completed: _t("Left"),
            absent: _t("Not in room"), unconfirmed: _t("Unconfirmed")}
        onMounted(() => this.run())
        onWillUnmount(() => { this.closed = true })
    }

    review() {
        if (this.state.busy) return
        this.state.confirm = guestNumber(this.state.number) || ""
        this.state.error = this.state.confirm ? "" : _t("Include + and the country code.")
    }

    async run(action, ...args) {
        const state = this.state
        if (this.closed || state.busy || (action === "invite" && !state.confirm)) return
        Object.assign(state, {busy: true, notice: "", error: ""})
        try {
            if (action) {
                if (action === "invite") {
                    args = [state.confirm]
                    state.number = ""
                }
                state.confirm = ""
                const result = await this.props.perform(action, ...args)
                if (this.closed) return
                if (result === null) return this.props.close()
                if (!result) state.notice = _t("Change not confirmed. Check the list before trying another action.")
                else if (action === "invite") state.notice = _t("Invitation sent. Refresh to check the answer.")
            }
            const roster = await this.props.perform("participants")
            if (this.closed) return
            if (!roster) return this.props.close()
            state.roster = roster
        } catch (error) {
            if (this.closed) return
            state.roster = null
            state.confirm = ""
            state.error = error.data?.message || _t("Cannot verify the conference. Check the active line and refresh.")
        } finally {
            if (!this.closed) state.busy = false
        }
    }
}
