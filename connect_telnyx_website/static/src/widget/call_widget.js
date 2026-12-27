/** @odoo-module **/

const { Component } = owl;
const { onPatched } = owl.hooks;
const { onWillPatch } = owl.hooks;
const { onWillUnmount } = owl.hooks;
const { useExternalListener } = owl.hooks;
const { useRef } = owl.hooks;
const { useState } = owl.hooks;
import { loadAssets } from "@web/core/assets";
const loadJS = url => loadAssets({jsLibs: [url]});
import { _t } from "@web/core/l10n/translation";
import publicWidget from "web.public.widget";
import { GuestPhone } from "./guest_phone";

function inkColor(hex) {
    const [red, green, blue] = hex.slice(1).match(/../g).map((pair) => {
        const channel = parseInt(pair, 16) / 255;
        return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue > 0.179 ? "#000" : "#fff";
}

export class CallWidget extends Component {
    static template = "connect_telnyx_website.CallWidget";
    static props = {
        inline: { type: Boolean, optional: true },
        desk: { type: Boolean, optional: true },
    };
    static preview = false;

    setup() {
        this.preview = this.constructor.preview;
        this.config = document.getElementById("o_telnyx_website_call")?.dataset;
        this.audio = useRef("audio");
        this.pin = useRef("pin");
        this.button = useRef("button");
        this.panel = useRef("panel");
        this.state = useState({
            open: this.props.inline || false, phase: "idle", muted: false, keypad: false,
            elapsed: "00:00", digits: "",
        });
        this.keys = [..."123456789*0#"];
        onWillPatch(() => {
            this.hadFocus = this.panel.el?.contains(document.activeElement);
        });
        onPatched(() => {
            // The launcher, start and end buttons are replaced as the call changes.
            if (this.focusNext || (this.hadFocus && document.activeElement === document.body)) {
                (this.state.open ? this.panel : this.button).el?.focus({ preventScroll: true });
                this.focusNext = false;
            }
        });
        useExternalListener(window, "pagehide", () => this.phone?.stop());
        onWillUnmount(() => this.phone?.stop());
    }

    get style() {
        const color = this.config?.color || getComputedStyle(document.documentElement)
            .getPropertyValue("--primary").trim();
        if (/^#[0-9a-f]{6}$/i.test(color)) {
            return `--call-accent:${color};--call-ink:${inkColor(color)}`;
        }
        return "";
    }

    get connected() {
        return ["connected", "waiting", "active"].includes(this.state.phase);
    }

    get closeLabel() {
        return this.inCall ? _t("Minimize") : _t("Close");
    }

    get inCall() {
        return this.connected || ["checking", "microphone", "connecting"].includes(this.state.phase);
    }

    get message() {
        if (this.preview && !this.config) {
            return _t("Choose this website on a Telnyx number to publish the button.");
        }
        if (this.props.desk) {
            const prompt = {
                idle: _t("Enter your personal PIN to start a voice call."),
                checking: _t("Checking PIN…"),
                invalid_pin: _t("PIN not accepted. Check your PIN or contact your administrator."),
                rate: _t("Too many attempts. Please try again later."),
                denied: _t("Allow microphone access and try again."),
                unsupported: _t("Use a supported browser over HTTPS."),
                failed: _t("Sales Desk is unavailable. Please try again later."),
            }[this.state.phase];
            if (prompt) {
                return prompt;
            }
        }
        return {
            idle: _t("Use your microphone to talk with us."),
            microphone: _t("Allow microphone access to continue."),
            connecting: _t("Connecting…"),
            connected: _t("Connecting…"),
            waiting: _t("Waiting for the team…"),
            active: _t("On the call"),
            ended: _t("Call ended"),
            occupied: _t("You already have a call on this page."),
            denied: _t("Check microphone access, then try again or call by phone."),
            unsupported: _t("Browser calling is unavailable here. Call by phone instead."),
            failed: _t("Couldn’t connect. Try again or call by phone."),
            rate: _t("Please wait a minute before calling again."),
            busy: _t("The line is busy. Please try again later."),
            "no-answer": _t("No answer. Please try again later."),
        }[this.state.phase];
    }

    toggle() {
        this.focusNext = true;
        this.state.open = !this.state.open;
    }

    start() {
        if (this.preview || this.inCall) {
            return;
        }
        let pin;
        if (this.props.desk) {
            if (!this.pin.el?.reportValidity()) {
                return;
            }
            pin = this.pin.el.value;
            this.pin.el.value = "";
        }
        this.phone?.stop();
        Object.assign(this.state, { muted: false, keypad: false, digits: "", elapsed: "00:00" });
        this.phone = new GuestPhone(this.audio.el, (phase) => {
            this.state.phase = phase;
            if (phase === "connected") {
                this.startClock();
            }
            if (!this.inCall) {
                clearInterval(this.interval);
            }
        });
        this.phone.start(() => loadJS("/connect_telnyx/static/src/lib/telnyx-webrtc.js?v=2.29.0"), pin);
    }

    startClock() {
        const start = Date.now();
        this.interval = setInterval(() => {
            const seconds = Math.floor((Date.now() - start) / 1000);
            const minutes = String(Math.floor(seconds / 60)).padStart(2, "0");
            this.state.elapsed = minutes + ":" + String(seconds % 60).padStart(2, "0");
        }, 1000);
    }

    mute() {
        this.state.muted = !this.state.muted;
        this.phone.mute(this.state.muted);
    }

    digit(key) {
        if (this.connected && this.keys.includes(key)) {
            this.phone.call.dtmf(key);
            this.state.digits = (this.state.digits + (this.props.desk ? "•" : key)).slice(-16);
        }
    }

    onKeydown(event) {
        if (event.key === "Escape" && this.connected && this.state.keypad) {
            this.state.keypad = false;
        } else if (event.key === "Escape" && !this.props.inline) {
            this.toggle();
        } else if (!event.altKey && !event.ctrlKey && !event.metaKey) {
            this.digit(event.key);
        }
    }
}

class CallPreview extends CallWidget {
    static preview = true;
}

// Odoo 15 loads the templates of a page only for its old widgets.
let templates;
function loadTemplates() {
    templates ||= fetch("/connect_telnyx_website/static/src/widget/call_widget.xml", { cache: "no-cache" })
        .then((response) => response.text())
        .then((xml) => owl.Component.env.qweb.addTemplates(xml.replace(/ owl="1"/g, "")));
    return templates;
}

// The 15.0 website starts publicWidget instances on pages and snippet drops.
publicWidget.registry.ConnectCallWidget = publicWidget.Widget.extend({
    selector: 'owl-component[name="connect_telnyx_website.CallWidget"]',
    disabledInEditableMode: false,
    async start() {
        await this._super(...arguments);
        const ComponentClass = this.editableMode ? CallPreview : CallWidget;
        const props = JSON.parse(this.el.getAttribute("props") || "{}");
        try {
            await loadTemplates();
            this.component = new ComponentClass(null, props);
            await this.component.mount(this.el);
        } catch (error) {
            // A failed widget must not stop the other scripts of the page.
            console.error(error);
        }
    },
    destroy() {
        this.component?.destroy();
        this._super(...arguments);
    },
});
