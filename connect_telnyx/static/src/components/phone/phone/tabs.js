/** @odoo-module **/

// A Web Lock, never a timer or a shared token, grants ownership of the SDK.
// Heartbeats only refresh presentation and let survivors request a free lock.
export class PhoneTabs {
    constructor(scope, handler, browser = window) {
        this.name = "connect-telnyx:" + scope
        this.handler = handler
        this.browser = browser
        this.owner = false
        this.shared = Boolean(browser.navigator.locks && browser.BroadcastChannel && browser.crypto.randomUUID)
        this.id = this.shared ? browser.crypto.randomUUID() : ""
        this.ownerId = null
        this.snapshot = null
        this.revision = 0
        this.lastSeen = 0
        this.pending = null
        this.stopUntil = 0
        this.popup = false
        this.epoch = 0
    }

    start(invite = null) {
        if (this.started) return
        this.started = true
        if (!this.shared) return this.becomeOwner()
        this.popup = Boolean(invite)
        this.channel = new this.browser.BroadcastChannel(this.name)
        this.channel.onmessage = ({data}) => this.receive(data)
        this.send("hello", {invite})
        this.elect()
        this.timer = setInterval(() => {
            if (this.owner) this.publish(true)
            else if (Date.now() - this.lastSeen > 4500) {
                this.send("hello")
                this.elect()
            }
        }, 2400)
    }

    send(type, data = {}) {
        this.channel?.postMessage({...data, type, from: this.id, at: Date.now()})
    }

    elect() {
        if (this.owner || this.seeking || !this.started || Date.now() < this.stopUntil) return
        const epoch = this.epoch
        this.seeking = true
        this.browser.navigator.locks.request(this.name, {ifAvailable: true}, lock => {
            this.seeking = false
            if (!lock || !this.started || epoch !== this.epoch || Date.now() < this.stopUntil) return
            return new Promise(release => {
                this.release = release
                this.becomeOwner()
            })
        }).catch(() => {
            this.seeking = false
            this.handler.unavailable()
        })
    }

    becomeOwner() {
        this.owner = true
        this.ownerId = this.id
        this.generation = this.shared ? this.browser.crypto.randomUUID() : ""
        this.revision = 0
        this.lastState = ""
        this.snapshot = null
        this.pending = null
        this.handler.acquired(this.popup)
        this.publish(true)
    }

    publish(force = false) {
        if (!this.owner || !this.shared) return
        const snapshot = this.handler.snapshot()
        const text = JSON.stringify(snapshot)
        if (this.lastState !== text) {
            this.lastState = text
            this.revision++
        } else if (!force) return
        this.send("state", {generation: this.generation, revision: this.revision, snapshot, popup: this.popup})
    }

    async moveRegistration(to) {
        if (!this.owner || this.moving || this.handler.busy()) return
        this.moving = true
        this.pending = null
        const epoch = this.epoch
        try {
            await this.handler.relinquish()
            // The old client is already disconnected. A late pending action
            // must not keep its lock and strand both windows without audio.
            if (!this.started || epoch !== this.epoch) return
            this.stopUntil = Date.now() + 4000
            this.owner = false
            this.ownerId = null
            this.release?.()
            this.release = null
            this.send("vacant", {to})
        } finally {
            this.moving = false
        }
    }

    openWindow() {
        if (!this.owner || !this.shared || this.popup || this.handler.busy()) return false
        const id = this.browser.crypto.randomUUID()
        this.pending = {id, until: Date.now() + 20000}
        this.browser.open("/odoo?tnx_window=" + id, "_blank",
            "popup,width=410,height=652,noopener,noreferrer")
        clearTimeout(this.openTimeout)
        this.openTimeout = setTimeout(() => {
            if (this.pending?.id !== id) return
            this.pending = null
            this.handler.unavailable()
        }, 20000)
        return true
    }

    command(name, phone = null) {
        if (!this.started || this.owner || !this.ownerId || !this.snapshot) return false
        this.send("control", {to: this.ownerId, generation: this.generation, revision: this.revision,
            command: name, phone, message: this.browser.crypto.randomUUID()})
        return true
    }

    receive(data) {
        if (!this.started || !data || data.from === this.id || typeof data.from !== "string" ||
            !Number.isFinite(data.at) || Math.abs(Date.now() - data.at) > 4000) return
        if (this.owner) {
            if (data.type === "hello") {
                if (this.pending && this.pending.id === data.invite && Date.now() < this.pending.until &&
                    !this.handler.busy()) this.moveRegistration(data.from)
                else this.publish(true)
            } else if (data.type === "control" && data.to === this.id && !this.moving) {
                this.publish()
                if (data.generation !== this.generation || data.revision !== this.revision ||
                    !data.message || this.handling || this.handled === data.message) return this.publish(true)
                this.handled = data.message
                this.handling = true
                Promise.resolve().then(() => {
                    if (this.owner && this.generation === data.generation && this.revision === data.revision) {
                        return this.handler.control(data.command, data.phone, data.from)
                    }
                }).catch(() => this.handler.unavailable()).finally(() => {
                    this.handling = false
                    this.publish(true)
                })
            } else if (data.type === "leaving") {
                this.handler.peerClosed(data.from)
            }
            return
        }
        if (data.type === "state") {
            if (!data.snapshot || (data.generation === this.generation && data.revision < this.revision)) return
            this.ownerId = data.from
            this.generation = data.generation
            this.revision = data.revision
            this.snapshot = data.snapshot
            this.lastSeen = Date.now()
            this.handler.received(this.snapshot, data.popup)
        } else if (data.type === "vacant" && (!data.to || data.to === this.id)) {
            this.ownerId = null
            this.snapshot = null
            this.stopUntil = 0
            this.handler.lost()
            clearTimeout(this.claimTimeout)
            this.claimTimeout = setTimeout(() => this.elect(), 90)
        }
    }

    close() {
        if (!this.started) return
        this.started = false
        this.epoch++
        clearTimeout(this.openTimeout)
        clearTimeout(this.claimTimeout)
        clearInterval(this.timer)
        this.send(this.owner ? "vacant" : "leaving")
        this.channel?.close()
        this.channel = null
        this.release?.()
        this.release = null
        this.owner = false
        this.ownerId = null
        this.snapshot = null
        this.lastSeen = 0
        this.stopUntil = 0
    }
}
