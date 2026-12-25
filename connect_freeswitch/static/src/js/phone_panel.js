/** @odoo-module **/

const { Component } = owl;
const { useState } = owl.hooks;
const { onMounted } = owl.hooks;
const { onWillUnmount } = owl.hooks;
import { _t } from "@web/core/l10n/translation";
import { ConnectBrand } from "@connect/components/brand/brand";
import { PhoneDialpad } from "./phone_systray";
import { ParkingPanel } from "./parking_panel";


export class PhonePanel extends Component {
    static template = "connect_freeswitch.PhonePanel";
    static components = { PhoneDialpad, ParkingPanel, ConnectBrand };
    static props = {
        bus: Object,
        displayMode: String,
        getPhoneState: Function,
        getVertoClient: Function,
        connect: Function,
    };

    setup() {
        this.state = useState({
            showDialpad: false,
            activeTab: "dialer",
            ...this.props.getPhoneState(),
        });

        this._onStateChanged = ({ detail }) => {
            this.state.vertoState = detail.vertoState;
        };
        this._onCallStateChanged = ({ detail }) => {
            // An auto-answered parking callback skips the incoming state.
            const autoAnswered = this.state.callState === "idle" && detail.callState === "active";
            this.state.callState = detail.callState;
            if (detail.callState === "incoming" || autoAnswered) {
                this.state.activeTab = "dialer";
            }
            if (detail.callState === "idle") {
                this.state.callerName = "";
                this.state.callerNumber = "";
            } else {
                if (detail.callerName) this.state.callerName = detail.callerName;
                if (detail.callerNumber) this.state.callerNumber = detail.callerNumber;
            }
        };
        this._onToggle = ({ detail }) => {
            if (detail && detail.show !== undefined) {
                this.state.showDialpad = detail.show;
            } else {
                this.state.showDialpad = !this.state.showDialpad;
            }
        };
        this._onClose = () => {
            this.state.showDialpad = false;
        };
        this._onNavigated = () => {
            if (this.props.displayMode === "dropdown") {
                this.state.showDialpad = false;
            }
        };

        onMounted(() => {
            this.props.bus.addEventListener("phoneStateChanged", this._onStateChanged);
            this.props.bus.addEventListener("phoneCallStateChanged", this._onCallStateChanged);
            this.props.bus.addEventListener("phoneToggle", this._onToggle);
            this.props.bus.addEventListener("phoneClose", this._onClose);
            this.props.bus.addEventListener("phoneNavigated", this._onNavigated);

            // Verto can register or receive an invite while Owl is mounting.
            const phoneState = this.props.getPhoneState();
            Object.assign(this.state, phoneState);
            if (phoneState.callState === "incoming") {
                this.state.showDialpad = true;
            }
        });

        onWillUnmount(() => {
            this.props.bus.removeEventListener("phoneStateChanged", this._onStateChanged);
            this.props.bus.removeEventListener("phoneCallStateChanged", this._onCallStateChanged);
            this.props.bus.removeEventListener("phoneToggle", this._onToggle);
            this.props.bus.removeEventListener("phoneClose", this._onClose);
            this.props.bus.removeEventListener("phoneNavigated", this._onNavigated);
        });
    }

    getStateText() {
        switch (this.state.vertoState) {
            case "disconnected": return _t("Disconnected");
            case "connecting": return _t("Connecting...");
            case "reconnecting": return _t("Reconnecting...");
            case "registered": return _t("Ready");
            case "error": return _t("Error");
            default: return this.state.vertoState;
        }
    }

    get modeClass() {
        return this.props.displayMode === "float" ? "o_phone_mode_float" : "o_phone_mode_dropdown";
    }

    closeDialpad() {
        this.state.showDialpad = false;
    }

    setTab(tab) {
        this.state.activeTab = tab;
    }
}
