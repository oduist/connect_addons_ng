/** @odoo-module **/

// A local event source used in place of the SDK. No network, microphone,
// application commands, browser storage or synthetic ledger entries.
export class PracticePhone {
    constructor(update) {
        this.update = update
        this.next = 0
        this.calls = new Set()
    }

    _call(direction, number) {
        let timer
        const update = state => {
            if (!this.calls.has(call)) return false
            call.state = state
            if (state === "hangup") {
                clearTimeout(timer)
                this.calls.delete(call)
            }
            this.update({type: "callUpdate", call})
            return true
        }
        const call = {
            id: "practice-" + (++this.next), direction, options: {remoteCallerNumber: number},
            state: direction === "inbound" ? "ringing" : "trying",
            muteAudio() { this.muted = true },
            unmuteAudio() { this.muted = false },
            async hold() { return update("held") },
            async unhold() { return update("active") },
            async answer() { return update("active") },
            hangup() { update("hangup") },
            dtmf() {},
        }
        this.calls.add(call)
        if (direction === "outbound") timer = setTimeout(() => update("active"), 700)
        else update("ringing")
        return call
    }

    incoming() {
        return this._call("inbound", "0000")
    }

    newCall({destinationNumber}) {
        return this._call("outbound", destinationNumber)
    }

    disconnect() {
        for (const call of this.calls) call.hangup()
    }
}
