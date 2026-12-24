/** @odoo-module **/

import { _t } from "@web/core/l10n/translation"

// The original tab keeps the SDK, audio elements and microphone. Only
// buttons and text live in the auxiliary window, which may close at any time.
export class MiniPhone {
    constructor(phone) {
        this.phone = phone
    }

    async open() {
        if (this.root || this.opening || !this.phone.session) return
        this.opening = true
        const original = this.phone.session
        let child
        try {
            child = await window.documentPictureInPicture?.requestWindow({width: 346, height: 155})
        } catch {
            // Unsupported browser, missing user activation or browser policy.
        }
        this.opening = false
        if (original !== this.phone.session || original.ended) {
            child?.close()
            return
        }
        const doc = child?.document || document
        this.child = child
        if (child) {
            doc.title = _t("Connect Phone")
            doc.body.style.margin = "0"
            child.addEventListener("pagehide", () => {
                if (child === this.child) this.close(true)
            }, {once: true})
        }
        const add = (parent, tag, css = "") => {
            const node = doc.createElement(tag)
            node.style.cssText = css
            parent.appendChild(node)
            return node
        }
        const root = this.root = add(doc.body, "section", [
            "background:#fff;color:#212529;padding:14px;box-sizing:border-box;font:14px/1.35 system-ui,sans-serif;",
            child ? "min-height:100vh" :
                "position:fixed;bottom:16px;right:12px;width:340px;max-width:95vw;z-index:1110;" +
                "border:1px solid #d5ced5;box-shadow:0 6px 25px #15203429;border-radius:12px;",
        ].join(""))
        root.className = "o_tnx_mini_phone"
        root.setAttribute("aria-label", _t("Mini phone"))
        const header = add(root, "div", "display:flex;align-items:center;gap:8px;")
        this.name = add(header, "strong", "font-size:17px;flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;")
        const button = (parent, text, press, color = "#514357", bg = "#f1edf2") => {
            const node = add(parent, "button",
                "cursor:pointer;padding:9px 10px;border:0;border-radius:7px;font:600 13px system-ui;" +
                "background:" + bg + ";color:" + color)
            node.type = "button"
            node.textContent = text
            node.onclick = () => { if (parent === header || this.line === this.phone.session) press() }
            return node
        }
        button(header, _t("Expand"), () => this.close())
        this.status = add(root, "div", "color:#596475;font-variant-numeric:tabular-nums;margin:3px 0 12px;")
        const controls = add(root, "div", "display:flex;gap:7px;flex-wrap:wrap")
        this.answer = button(controls, _t("Answer"), () => this.phone._onClickAcceptIncoming(), "white", "#017e70")
        this.mute = button(controls, "", () => this.phone._onClickMicrophoneMute())
        this.hold = button(controls, "", () => this.phone._onClickHold())
        this.hangup = button(controls, "", () => this.phone._onClickEndCall(), "white", "#be3443")
        this.phone.state.isDisplay = false
        this.sync()
    }

    sync() {
        if (!this.root) return
        const {session: line, state: s} = this.phone
        if (!line || line.ended) return this.close()
        this.line = line
        this.name.textContent = s.callerId.partnerName || line.number || _t("Call")
        this.status.textContent = [
            this.phone.practice ? _t("Practice") : "",
            s.callerId.partnerName ? line.number : "",
            s.inIncoming ? _t("Incoming call") : s.isHeld ? _t("On hold") : s.callDurationTime || _t("Connecting"),
            s.otherLine?.waiting ? _t("Second caller waiting") : "",
            s.capture?.state === "on" ? _t("Recording") : "",
            s.capture?.state === "error" ? _t("Recording unconfirmed") : "",
        ].filter(Boolean).join(" · ")
        this.answer.hidden = !s.inIncoming
        this.mute.hidden = this.hold.hidden = !line.accepted
        this.hold.disabled = s.holdPending || s.switchPending || s.handoff
        this.mute.disabled = this.hold.disabled || s.isHeld
        this.mute.textContent = s.isMicrophoneMute ? _t("Unmute") : _t("Mute")
        this.hold.textContent = s.isHeld ? _t("Resume") : _t("Hold")
        this.hangup.textContent = s.inIncoming ? _t("Decline") : _t("End call")
    }

    close(fromWindow = false) {
        if (!this.root) return
        const win = this.child
        this.root.remove()
        this.root = this.child = this.line = null
        if (!fromWindow && win && !win.closed) win.close()
        if (this.phone.session) this.phone.state.isDisplay = true
    }
}
