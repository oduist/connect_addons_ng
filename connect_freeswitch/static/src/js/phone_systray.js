/** @odoo-module **/

const { Component } = owl;
const { useState } = owl.hooks;
const { useRef } = owl.hooks;
const { onMounted } = owl.hooks;
const { onWillUnmount } = owl.hooks;
const { onWillUpdateProps } = owl.hooks;
import { useService } from "@web/core/utils/hooks";
import { _t } from "@web/core/l10n/translation";


export class PhoneDialpad extends Component {
    static template = "connect_freeswitch.PhoneDialpad";
    static props = {
        vertoClient: { type: Object, optional: true },
        state: String,
        callState: String,
        callerName: { type: String, optional: true },
        callerNumber: { type: String, optional: true },
    };

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.state = useState({
            number: "",
            muted: false,
            callDuration: 0,
            recordingState: "off",
            recordingBusy: false,
            recordingError: "",
            recordingPath: "",
        });

        this.keys = [
            ["1", ""], ["2", "ABC"], ["3", "DEF"],
            ["4", "GHI"], ["5", "JKL"], ["6", "MNO"],
            ["7", "PQRS"], ["8", "TUV"], ["9", "WXYZ"],
            ["*", ""], ["0", "+"], ["#", ""],
        ];
        this.numberInput = useRef("numberInput");
        this.durationInterval = null;
        this.lastRecordingCallId = null;

        onMounted(() => {
            this.numberInput.el?.focus();
            this._syncRecordingForProps(this.props);
        });

        onWillUpdateProps((nextProps) => {
            this._syncRecordingForProps(nextProps);
        });

        onWillUnmount(() => {
            this._stopDurationTimer();
        });
    }

    onInputKeydown(ev) {
        if (ev.key === "Enter") {
            this.onCall();
        }
    }

    get canCall() {
        return Boolean(this.state.number)
            && this.props.state === "registered"
            && this.props.callState === "idle"
            && this.props.vertoClient?.state === "registered";
    }

    get isIncoming() {
        return this.props.callState === "incoming";
    }

    onKeyPress(digit) {
        if (this.props.callState === "active") {
            this.props.vertoClient?.sendDTMF(digit);
        } else if (this.props.callState === "idle") {
            this.state.number += digit;
            this.numberInput.el?.focus();
        }
    }

    onBackspace() {
        this.state.number = this.state.number.slice(0, -1);
        this.numberInput.el?.focus();
    }

    onClear() {
        this.state.number = "";
    }

    async onCall() {
        // Match the formatting accepted by click-to-call for pasted numbers.
        const destination = this.state.number.replace(/[\s().-]/g, "");
        if (!this.canCall || !destination) return;

        try {
            await this.props.vertoClient.call(destination);
        } catch (error) {
            console.error("Call failed:", error);
            this._notifyCallFailed();
        }
    }

    async onAnswer() {
        if (!this.props.vertoClient) return;

        try {
            await this.props.vertoClient.answer();
        } catch (error) {
            console.error("Answer failed:", error);
            this._notifyCallFailed();
        }
    }

    _notifyCallFailed() {
        this.notification.add(
            _t("The call could not be connected. Check your microphone and the phone status."),
            { type: "danger" },
        );
    }

    async onHangup() {
        if (!this.props.vertoClient) return;

        await this.props.vertoClient.hangup();
    }

    onToggleMute() {
        if (this.props.vertoClient) {
            this.state.muted = this.props.vertoClient.toggleMute();
        }
    }

    getRecordingCallId(vertoClient = this.props.vertoClient) {
        if (!vertoClient || typeof vertoClient.getCallId !== "function") {
            return "";
        }
        return vertoClient.getCallId();
    }

    _recordingPayload(vertoClient = this.props.vertoClient) {
        return {
            provider: "freeswitch",
            call_id: this.getRecordingCallId(vertoClient),
            recording_path: this.state.recordingPath,
        };
    }

    _applyRecordingResult(result) {
        if (!result) return;
        this.state.recordingState = result.state || "off";
        this.state.recordingPath = result.recording_path || "";
        this.state.recordingError = result.error || "";
        this.state.recordingBusy = ["starting", "stopping"].includes(this.state.recordingState);
    }

    _syncRecordingForProps(props) {
        const callId = this.getRecordingCallId(props.vertoClient);
        this.state.muted = props.vertoClient?.isMuted() || false;
        if (props.callState !== "active") {
            this._stopDurationTimer();
            this.state.callDuration = 0;
            this.lastRecordingCallId = null;
            this.state.recordingState = "off";
            this.state.recordingBusy = false;
            this.state.recordingError = "";
            this.state.recordingPath = "";
            return;
        }
        if (callId && callId !== this.lastRecordingCallId) {
            this.lastRecordingCallId = callId;
            this._startDurationTimer(props.vertoClient.currentCall?.answeredAt);
            this.syncRecordingState(props.vertoClient);
        }
    }

    async syncRecordingState(vertoClient = this.props.vertoClient) {
        const callId = this.getRecordingCallId(vertoClient);
        if (!callId) {
            this.state.recordingState = "off";
            this.state.recordingError = _t("Call UUID unavailable");
            return;
        }
        try {
            const result = await this.orm.call(
                "connect.channel",
                "get_softphone_recording_state",
                [this._recordingPayload(vertoClient)]
            );
            if (callId === this.lastRecordingCallId) this._applyRecordingResult(result);
        } catch (error) {
            if (callId !== this.lastRecordingCallId) return;
            console.warn("Recording state sync failed:", error);
            this.state.recordingState = "error";
            this.state.recordingError = error.message || String(error);
        }
    }

    isRecordingOn() {
        return this.state.recordingState === "on" || this.state.recordingState === "starting";
    }

    get canRecord() {
        return this.props.callState === "active" && Boolean(this.getRecordingCallId());
    }

    isRecordingButtonDisabled() {
        return this.state.recordingBusy || !this.canRecord;
    }

    getRecordingTitle() {
        if (!this.canRecord) {
            return _t("Recording unavailable");
        }
        if (this.state.recordingBusy) {
            return this.state.recordingState === "starting" ? _t("Starting recording") : _t("Stopping recording");
        }
        if (this.state.recordingState === "error") {
            return this.state.recordingError || _t("Recording error");
        }
        return this.isRecordingOn() ? _t("Stop Recording") : _t("Start Recording");
    }

    getRecordingIconClass() {
        if (this.state.recordingState === "error") {
            return "fa fa-exclamation-triangle";
        }
        if (this.state.recordingBusy) {
            return "fa fa-spinner fa-spin";
        }
        return this.isRecordingOn() ? "fa fa-stop-circle" : "fa fa-dot-circle-o";
    }

    async onToggleRecording() {
        if (this.isRecordingButtonDisabled()) return;
        const callId = this.getRecordingCallId();
        const action = this.isRecordingOn() ? "stop_softphone_recording" : "start_softphone_recording";
        this.state.recordingBusy = true;
        this.state.recordingState = this.isRecordingOn() ? "stopping" : "starting";
        try {
            const result = await this.orm.call(
                "connect.channel",
                action,
                [this._recordingPayload()]
            );
            if (callId === this.lastRecordingCallId) this._applyRecordingResult(result);
        } catch (error) {
            if (callId !== this.lastRecordingCallId) return;
            this.state.recordingState = action === "stop_softphone_recording" ? "on" : "off";
            this.state.recordingError = error.message || String(error);
            this.state.recordingBusy = false;
            this.notification.add(this.state.recordingError, {
                title: _t("Recording"),
                type: "danger",
                sticky: false,
            });
        }
    }

    _startDurationTimer(answeredAt = Date.now()) {
        this._stopDurationTimer();
        const update = () => {
            this.state.callDuration = Math.floor((Date.now() - answeredAt) / 1000);
        };
        update();
        this.durationInterval = setInterval(update, 1000);
    }

    _stopDurationTimer() {
        if (this.durationInterval) {
            clearInterval(this.durationInterval);
            this.durationInterval = null;
        }
    }

    formatDuration(seconds) {
        const mins = Math.floor(seconds / 60);
        const secs = seconds % 60;
        return `${mins.toString().padStart(2, '0')}:${secs.toString().padStart(2, '0')}`;
    }

    getCallStateText() {
        switch (this.props.callState) {
            case "idle": return "";
            case "calling": return _t("Calling...");
            case "ringing": return _t("Ringing...");
            case "active": return this.formatDuration(this.state.callDuration);
            case "incoming": return _t("Incoming call");
            default: return this.props.callState;
        }
    }

    get displayCallerName() {
        return this.props.callerName || this.props.callerNumber
            || this.props.vertoClient?.currentCall?.destination || _t("Unknown");
    }
}


export class PhoneSystray extends Component {
    static template = "connect_freeswitch.PhoneSystray";
    static props = {
        bus: Object,
        displayMode: String,
        getPhoneState: Function,
    };

    setup() {
        const { vertoState, callState } = this.props.getPhoneState();
        this.state = useState({ vertoState, callState });

        this._onStateChanged = ({ detail }) => {
            this.state.vertoState = detail.vertoState;
        };
        this._onCallStateChanged = ({ detail }) => {
            this.state.callState = detail.callState;
        };

        onMounted(() => {
            this.props.bus.addEventListener("phoneStateChanged", this._onStateChanged);
            this.props.bus.addEventListener("phoneCallStateChanged", this._onCallStateChanged);

            const { vertoState, callState } = this.props.getPhoneState();
            this.state.vertoState = vertoState;
            this.state.callState = callState;
        });

        onWillUnmount(() => {
            this.props.bus.removeEventListener("phoneStateChanged", this._onStateChanged);
            this.props.bus.removeEventListener("phoneCallStateChanged", this._onCallStateChanged);
            this.props.bus.trigger("phoneNavigated");
        });
    }

    toggleDialpad() {
        this.props.bus.trigger("phoneToggle");
    }

    getIconClass() {
        switch (this.state.vertoState) {
            case "registered":
                return this.state.callState !== "idle" ? "text-success" : "";
            case "connecting":
            case "reconnecting":
                return "text-warning";
            case "error":
                return "text-danger";
            default:
                return "text-muted";
        }
    }
}
