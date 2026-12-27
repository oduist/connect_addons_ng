/** @odoo-module **/
"use strict"
import {sprintf} from "@web/core/utils/strings"
import {ConnectBrand} from "@connect/components/brand/brand"
import {syncHold, toggleHold, withHeldLine} from "./hold"
import {contactNumber, isDialNumber, microphoneConstraints, PhoneLines, replaceMicrophone} from "./lines"
import {watchRecording, setRecording} from "./recording"
import {finishQuality, networkCheck, showLineQuality, startQuality} from "./network_quality"
import {briefingKey, captionKey, closeBriefing, showBriefing, showCaptions} from "./briefing"
import {PracticePhone} from "./practice"
import {PhoneChecks} from "./checks"
import {Participants} from "./participants"
import {forgetRoom, runRoomCommand, watchRoom} from "./hosted"
import {answerWithApproval, checkSupervision, isCoachInvite, forgetSupervision, respondToSupervision} from "./supervision"
import {ConfirmationDialog} from "@connect_telnyx/js/dialogs"
import {MiniPhone} from "./mini"
import {startPhoneTabs} from "./tab_controls"
import {chooseCallingDevice, mobileDialer} from "@connect_telnyx/widgets/device/call_method"
import { loadAssets } from "@web/core/assets";
const loadJS = url => loadAssets({jsLibs: [url]});
import {useService} from "@web/core/utils/hooks"
import {Calls} from "@connect/components/calls/calls"
import {Favorites} from "@connect_telnyx/components/phone/favorites/favorites"
import {NumberCard} from "@connect_telnyx/components/phone/contacts/number_card"
import {Contacts} from "@connect_telnyx/components/phone/contacts/contacts"
import {setFocus} from "@connect_telnyx/js/utils"
const { Component } = owl;
const { useState } = owl.hooks;
const { useRef } = owl.hooks;
const { onWillStart } = owl.hooks;
const { onMounted } = owl.hooks;
const { onPatched } = owl.hooks;
const { onWillUnmount } = owl.hooks;
const { useExternalListener } = owl.hooks;
import {debounce as useDebounced} from "@web/core/utils/timing"
import {user} from "@connect/utils/client"
import {session as odooSession} from "@web/session"
import {_t} from "@web/core/l10n/translation"

const uid = user.userId

// TelnyxRTC error codes, see the error catalog in lib/telnyx-webrtc.js.
// After these the SDK reconnects by itself (autoReconnect is on by
// default), for example when a laptop wakes up from sleep, so the user is
// not told about them.
const TELNYX_RECONNECTING_ERRORS = [
    45002, // WEBSOCKET_ERROR
    45004, // GATEWAY_FAILED
    48001, // NETWORK_OFFLINE
]
// The client gave up on its connection or its login. The phone recovers
// once with a fresh token and client, and tells the user only if that
// fails as well.
const TELNYX_CONNECTION_LOST_ERRORS = [
    45001, // WEBSOCKET_CONNECTION_FAILED
    45003, // RECONNECTION_EXHAUSTED
    46001, // LOGIN_FAILED
    46002, // INVALID_CREDENTIALS
    46003, // AUTHENTICATION_REQUIRED
]

// The SDK keeps an answered call when its microphone disappears.
const TELNYX_MICROPHONE_ERRORS = [42001, 42002, 42003]

export class Phone extends Component {
    static template = 'connect_telnyx.phone'
    static props = {
        bus: Object,
        token_data: Object
    }

    static components = {ConnectBrand, Calls, Contacts, Favorites}

    get session() {
        return this.lines.active
    }

    // SDK and peer updates can replace either party before Owl patches the buttons.
    get guardLineAction() {
        const active = this.session
        const other = this.lines.other
        const remote = this.state.remote
        const {id, mode} = this.state.assistance || {}
        return event => {
            if (active !== this.session || other !== this.lines.other ||
                id !== this.state.assistance?.id || mode !== this.state.assistance?.mode ||
                remote?.id !== this.state.remote?.id || remote?.otherId !== this.state.remote?.otherId) {
                event.preventDefault()
                event.stopPropagation()
            }
        }
    }

    setup() {
        super.setup()
        // OWL 1 calls setup() from the Component constructor, so keep everything here.
        this.bus = this.props.bus
        this.token = this.props.token_data.token
        this.practice = Boolean(this.props.token_data.practice)
        this.alertKey = "connect_telnyx_alerts:" + odooSession.db + ":" + uid
        this.mini = new MiniPhone(this)
        this.sipDomain = this.props.token_data.sip_domain
        this.callStatus = {
            NoAnswer: 'noanswer',
            Busy: 'busy',
            Rejected: 'busy',
            Answered: 'answered',
            Terminated: 'hangup',
            Canceled: 'canceled',
            Failed: 'failed'
        }
        this.tabs = {
            phone: 'phone',
            contacts: 'contacts',
            calls: 'calls',
            favorites: 'favorites',
        }
        this.status = {
            incoming: 'incoming',
            outgoing: 'outgoing',
            connecting: 'connecting',
            accepted: 'accepted',
            ended: 'ended'
        }
        this.state = useState({
            briefing: null,
            remote: null, remoteElapsed: "", controlledBy: "",
            health: {
                audio: null,
                role: "connecting",
                online: navigator.onLine, busy: false, retrying: false, status: "connecting",
                label: _t("Connecting"), detail: "",
                desktop: localStorage.getItem(this.alertKey) === "1" && window.Notification?.permission === "granted",
                denied: window.Notification?.permission === "denied",
            },
            isActive: true,
            isDisplay: false,
            isDisplayLastState: false,
            isMicrophoneMute: false,
            isHeld: false, capture: null,
            holdPending: false,
            forwardPending: false,
            canForward: false,
            isSoundMute: localStorage.getItem('connect_is_sound_mute') === 'true',
            isKeypad: true,
            isContacts: false,
            isFavorites: false,
            isCalls: false,
            isPartner: false,
            isTransfer: false,
            isForward: false,
            otherLine: null,
            switchPending: false,
            showSecondDial: false,
            secondNumber: '',
            choices: [],
            hasConsultation: false,
            roomStage: null,
            assistance: null,
            canComplete: false,
            handoff: false,
            isDialingPanel: false,
            inCall: false,
            inIncoming: false,
            isContactList: false,
            isWhatsapp: false,
            phoneNumber: '',
            countries: [],
            country: '',
            normalized: '',
            pendingNumber: false,
            callPhoneNumber: '',
            contact_search_query: '',
            user_search_query: '',
            partnerName: '',
            partnerId: '',
            partnerUrl: '',
            partnerIconUrl: '',
            users: [],
            activeTab: this.tabs.phone,
            callDurationTime: '',
            callerId: {},
            xTransferTo: '',
            xTransferInfo: '',
            xTransferPartner: false,
            phone_status: this.status.ended,
            calls: [],
        })
        this.callDuration = 0
        this.callDurationTimerInstance = null
        this.phoneInput = useRef('connect-phone-input')

        this.user = uid
        this.sipRegistered = false
        this.lastActiveTab = this.tabs.phone
        this.lines = new PhoneLines()
        this.userAgent = null
        this.call_popup_is_enabled = false
        this.call_popup_is_sticky = false
        this.phone_ring_volume = 70
        // Move Phone
        this.mousePosition = {}
        this.offset = [0, 0]
        this.isDown = false
        this.phoneRoot = useRef("phone-root")
        this.phoneHeader = useRef("phone-header")
        this.lastTokenRefresh = 0
        // Set while the phone rebuilds its client after losing the
        // connection; cleared when the client is ready again.
        this.connectionRecovering = false
        // Closes the "connection lost" error once the phone is back.
        this.closeConnectionError = null
        // OWL 1 has no .bind suffix for component props.
        this.closeFromBrand = () => this._onClickClose()
        // Sticky errors on screen, by message: the same one is not stacked.
        this.shownErrors = new Map()
        this.orm = useService('orm')
        this.dialog = useService('dialog')
        this.choosingDevice = false
        this.action = useService('action')
        this.notification = useService("notification")
        const notices = useService("connect.bus")
        const refreshAssistance = () => {
            for (const line of this.lines.lines.values()) checkSupervision(this, line)
        }
        onMounted(() => notices.subscribe("connect_telnyx.supervision", refreshAssistance))
        useExternalListener(document, "visibilitychange", () => {
            if (!document.hidden) refreshAssistance()
        })
        onWillUnmount(() => notices.unsubscribe("connect_telnyx.supervision", refreshAssistance))

        this.notify = (message, {title = 'Connect', sticky = null, type = 'info'}) => {
            if (sticky === null) {
                sticky = this.call_popup_is_sticky
            }
            if (this.call_popup_is_enabled) {
                this.notification.add(message, {title, sticky, type})
            }
        }

        // Errors are shown even when call popups are switched off: a call
        // that fails silently looks like a broken phone.
        this.notifyError = (message) => {
            if (this.shownErrors.has(message)) {
                return this.shownErrors.get(message)
            }
            const close = this.notification.add(message, {
                title: 'Connect', sticky: true, type: 'danger',
                onClose: () => this.shownErrors.delete(message),
            })
            this.shownErrors.set(message, close)
            return () => {
                this.shownErrors.delete(message)
                close()
            }
        }

        this.searchContacts = useDebounced((searchQuery) => {
            if (!this.state.inCall && this.state.isContactList && this.state.phoneNumber === searchQuery) {
                this.bus.trigger('busContactSearchQuery', {searchQuery, country: this.state.country})
            }
        }, 220)

        useExternalListener(window, "storage", event => this._syncAlertSettings(event))
        useExternalListener(window, "online", () => this._onBrowserOnline())
        useExternalListener(window, "offline", () => {
            if (this.state.briefing?.live) closeBriefing(this)
            this.state.health.online = false
            if (!this.practice) this._health("offline")
        })
        useExternalListener(document, "visibilitychange", () => {
            if (document.hidden && this.state.briefing?.live) closeBriefing(this)
        })
        onPatched(() => {
            if (this.state.briefing?.live && (!this.canShowCaptions ||
                    !this.state.isDisplay || !this.state.isDialingPanel)) closeBriefing(this)
            this.mini.sync()
            this._syncTray()
            // OWL 1 observes a state for its own component only.
            this.bus.trigger('busPhonePatched')
            this.peers?.publish()
        })
        useExternalListener(window, "beforeunload", event => {
            if (this.session && !this.practice) {
                event.preventDefault()
                event.returnValue = true
            }
        })
        useExternalListener(window, "pagehide", () => this._leavePhone())
        useExternalListener(window, "pageshow", event => {
            if (event.persisted && !this.peers?.started) startPhoneTabs(this)
        })
        onWillUnmount(() => {
            this._leavePhone()
        })
        onWillStart(async () => {
            if (!this.practice) {
                try {
                    await loadJS('/connect_telnyx/static/src/lib/telnyx-webrtc.js?v=2.29.0')
                } catch {
                    this._health("error", _t("Unable to load the phone software. Check the network and reload."))
                }
            }
        })

        useExternalListener(this.bus, 'busTelnyxCard', ({detail}) => this._showNumberCard(detail.number, detail.partner))
        useExternalListener(this.bus, 'busTelnyxNormalized', ({detail}) => {
            if (detail.query === this.state.phoneNumber && detail.country === this.state.country) {
                this.state.normalized = detail.number || ''
            }
        })
        useExternalListener(this.bus, 'busPhoneMakeCall', ({detail}) => this.prepareCall(detail))
        useExternalListener(this.bus, 'busPhoneMakeForward', ({detail}) => this._busPhoneMakeForward(detail))
        useExternalListener(this.bus, 'busPhoneToggleDisplay', ({detail}) => this._busPhoneToggleDisplay(detail))
        useExternalListener(this.bus, 'busPhoneHangUp', ({detail}) => this._busPhoneHangUp(detail))

        onMounted(() => {
            startPhoneTabs(this)
            this.orm.call('connect.user', 'telnyx_countries').then(countries => {
                this.state.countries = countries
            }).catch(() => this.notification.add(_t("Country list unavailable."), {type: 'warning'}))

            const self = this
            const phoneRoot = this.phoneRoot.el
            this.phoneHeader.el.addEventListener("mousedown", function (e) {
                if (e.target.closest("button")) return
                self.isDown = true
                self.offset = [
                    phoneRoot.offsetLeft - e.clientX,
                    phoneRoot.offsetTop - e.clientY
                ]
            }, true)
        })

        useExternalListener(document, "mouseup", () => {
            this.isDown = false
        }, true)

        useExternalListener(document, "mousemove", event => {
            const phoneRoot = this.phoneRoot.el
            if (this.isDown) {
                event.preventDefault()
                this.mousePosition = {
                    x: event.clientX,
                    y: event.clientY
                }
                const px = this.mousePosition.x + this.offset[0]
                const py = this.mousePosition.y + this.offset[1]
                const cx = document.documentElement.clientWidth
                const cy = document.documentElement.clientHeight

                let left = px < 10 ? 0 : px
                left = Math.max(0, Math.min(left, cx - phoneRoot.offsetWidth))
                let top = py < 10 ? 0 : py
                top = Math.max(0, Math.min(top, cy - phoneRoot.offsetHeight))

                phoneRoot.style.left = left + "px"
                phoneRoot.style.top = top + "px"
            }
        }, true)
    }

    get canShowCaptions() {
        return !this.practice && !this.state.isHeld && Boolean(captionKey(this.session))
    }

    get canShowBriefing() {
        const line = this.session
        return this.practice ? line?.accepted && line.incoming && !line.ended : Boolean(briefingKey(line))
    }

    _toggleBriefing() {
        if (this.state.briefing) return closeBriefing(this)
        if (this.canShowCaptions) return showCaptions(this)
        return showBriefing(this, [
            {role: "user", text: _t("I need a repair appointment for my bike.")},
            {role: "assistant", text: _t("What needs fixing?")},
            {role: "user", text: _t("The front brake. Could I bring it in on Friday?")},
        ])
    }

    _leavePhone() {
        closeBriefing(this)
        clearTimeout(this.registrationTimer)
        clearTimeout(this.recoveryTimer)
        clearInterval(this.peerClock)
        this.peerClock = null
        this.mini.close()
        this._closeAlert()
        this.peers?.close()
        this.state.health.retrying = false
        const client = this.userAgent
        this.userAgent = null
        this.sipRegistered = false
        // Removing the active line first would resume the held microphone during teardown.
        this._disconnect(this.lines.other)
        this._disconnect(this.session)
        Promise.resolve(client?.disconnect()).catch(() => {})
        this.token = null
    }

    // The mini phone and dialogs hide the panel without a tray event of their own.
    _syncTray() {
        const {isDisplay, inCall, remote} = this.state
        this.bus.trigger('busTraySetState', {isDisplay, inCall: Boolean(inCall || remote)})
    }

    _busPhoneToggleDisplay() {
        this.state.isDisplayLastState = !this.state.isDisplay
        this.toggleDisplay()
    }

    async _busPhoneHangUp() {
        if (this.state.controlledBy) {
            if (!this.state.isDisplay) this.toggleDisplay()
            return
        }
        await this._onClickEndCall()
    }

    async _busPhoneMakeForward(phoneNumber) {
        const session = this.session
        if (!session?.accepted || session.ended || this.state.isHeld || this.state.holdPending ||
            this.state.forwardPending || this.state.switchPending || this.lines.other) return
        const sid = session.call.telnyxIDs?.telnyxCallControlId
        if (!sid || !session.incoming || session.callback || !phoneNumber) {
            this.notifyError(_t("Select an employee extension during an incoming call."))
            return
        }
        this.state.forwardPending = true
        try {
            await this.orm.call('connect.channel', 'forward_softphone_call', [{
                provider: 'telnyx', channel_sid: sid, number: phoneNumber,
            }])
        } catch (error) {
            if (session === this.session && !session.ended) {
                this.notifyError(error.data?.message || _t("Could not confirm transfer. Check the call."))
            }
        } finally {
            if (session === this.session) {
                this.state.forwardPending = false
                this.state.isDialingPanel = true
                this.state.isForward = false
                this.state.isContacts = false
            }
        }
    }

    async _longDestination(number) {
        if (this.practice) return number
        // A PBX extension may have as many digits as an international number.
        // Resolve it before passing the destination to the tab with audio.
        try {
            return await this.orm.call("connect.user", "telnyx_dial_destination", [number])
        } catch (error) {
            this.notifyError(error.data?.message || _t("Could not check the extension. Try again."))
            return null
        }
    }

    async prepareCall(props) {
        if (this.peers?.moving) return
        if (this.state.switchPending || this.state.handoff || this.choosingDevice || !props.phone) return
        if (this.session || this.state.remote) {
            // Contacts, History and Favorites keep their call buttons during a call.
            this.notification.add(_t("Finish the current call first. To call a second person, use Add in the call controls."),
                {type: "info"})
            return
        }
        if (!this.practice && (props.choose || mobileDialer()) && !String(props.phone).startsWith('*')) {
            this.choosingDevice = true
            const displayed = this.state.isDisplay
            try {
                const methods = await this.orm.call('connect.user', 'telnyx_call_methods')
                if (this.session || this.state.remote) return
                this.state.isDisplay = false
                const method = await chooseCallingDevice(this.dialog, props.phone, methods, this.orm)
                if (!method || this.session || this.state.remote) return
                if (method.id !== 'client') {
                    // The shared dispatcher may route callbacks to a different provider.
                    const available = await this.orm.call('connect.user', 'telnyx_call_methods', [true])
                    if (this.session || this.state.remote) return
                    if (!available.some(device => device.id === method.id)) {
                        this.notifyError(_t("Check the selected phone and choose Telnyx as your click-to-call provider."))
                        return
                    }
                    await this.orm.call('connect.settings', 'telnyx_originate_selected', [
                        props.phone, props.model || false, props.resId || false,
                    ], {telnyx_method: method.id})
                    this.notification.add(sprintf(_t("Answer %s to connect the call."), method.name), {type: 'info'})
                    return
                }
            } catch (error) {
                this.notifyError(error.data?.message || _t("Could not confirm the call. Check your phone before retrying."))
                return
            } finally {
                this.choosingDevice = false
                if (!this.session && !this.state.remote) this.state.isDisplay = displayed
            }
        }
        const digits = String(props.phone).replace(/[().\s-]/g, "")
        if (/^\+\d{16,}$/.test(digits)) {
            this.notifyError(_t("Check the international number."))
            return
        }
        if (/^[0-9]{9,}$/.test(digits)) {
            const {phoneNumber, country} = this.state
            this.choosingDevice = true
            const phone = await this._longDestination(digits)
            this.choosingDevice = false
            if (!phone || this.session || this.state.remote || this.state.switchPending || this.state.handoff ||
                phoneNumber !== this.state.phoneNumber || country !== this.state.country) return
            props = {...props, phone}
        } else if (isDialNumber(digits)) {
            // A stored number can contain spaces or brackets, which break the SIP address.
            props = {...props, phone: digits}
        }
        this.state.isContactList = false
        this.state.isDisplayLastState = this.state.isDisplay
        if (!this.peers.owner) {
            const number = String(props.phone).replace(/[().\s-]/g, "")
            if (!isDialNumber(number)) {
                this.notification.add(_t("Use the tab with audio for service codes."), {type: "info"})
            } else if (!["ready", "practice"].includes(this.state.health.status) || !this.peers.command("dial", number)) {
                this.notification.add(_t("Wait for the other phone window to connect."), {type: "warning"})
            }
            return
        }
        return this.makeCall(props)
    }

    async setCallStatus(status) {
        const currentCallStatus = this.callStatus[status] ? this.callStatus[status] : this.callStatus.Failed
        this.notify(currentCallStatus.toUpperCase(), {sticky: false})
    }

    _health(status, detail = "") {
        const labels = {
            connecting: _t("Connecting"), ready: _t("Ready"), offline: _t("Offline"),
            error: _t("Unavailable"), practice: _t("Practice"), reconnecting: _t("Reconnecting"),
        }
        Object.assign(this.state.health, {status, label: labels[status], detail})
        if (status !== "connecting") clearTimeout(this.registrationTimer)
    }

    _checks() {
        const displayed = this.state.isDisplay
        this.state.isDisplay = false
        this.dialog.add(PhoneChecks, {
            health: this.state.health, bus: this.bus, practice: this.practice,
            network: () => networkCheck(this),
            saveQuality: Boolean(this.props.token_data.saveQuality),
            micFilter: this.props.token_data.micFilter,
            incoming: () => {
                if (!this.practice || this.session) return
                if (this.peers.owner) this.userAgent.incoming()
                else this.peers.command("practice")
            },
            separate: () => this.peers.openWindow(),
            desktop: () => this._desktopAlerts(),
            retry: () => this.updateToken(true),
        }, {onClose: () => { if (displayed) this.state.isDisplay = true }})
    }

    _syncAlertSettings({key, storageArea}) {
        if (storageArea !== localStorage) return
        if (key === null || key === 'connect_is_sound_mute') {
            this.state.isSoundMute = localStorage.getItem('connect_is_sound_mute') === 'true'
            this.setIncomingVolume()
        }
        if (key === null || key === this.alertKey) {
            const health = this.state.health
            health.desktop = localStorage.getItem(this.alertKey) === '1' && window.Notification?.permission === 'granted'
            health.denied = window.Notification?.permission === 'denied'
            if (!health.desktop) this._closeAlert()
        }
    }

    async _desktopAlerts() {
        const health = this.state.health
        if (health.desktop) {
            health.desktop = false
            this._closeAlert()
        } else {
            try {
                health.desktop = (await Notification.requestPermission()) === "granted"
            } catch {
                health.desktop = false
            }
            health.denied = !health.desktop
        }
        localStorage.setItem(this.alertKey, health.desktop ? "1" : "0")
    }

    _closeAlert(line) {
        if (!this.desktopAlert || (line && this.alertLine !== line)) return
        this.desktopAlert.close()
        this.desktopAlert = this.alertLine = null
    }

    _ringAlert(line) {
        if (!document.hidden || !this.state.health.desktop || line.headers.get("autoAnswer") === "yes") return
        try {
            this._closeAlert()
            this.desktopAlert = new Notification(this.practice ? _t("Practice call") : _t("Incoming call"), {
                body: _t("Open the Connect phone to answer."), tag: this.alertKey, silent: true,
            })
            this.alertLine = line
            this.desktopAlert.onclick = () => {
                if (this.alertLine !== line || line.ended || line.accepted) return
                window.focus()
                this.state.isDisplay = true
                this._closeAlert(line)
            }
        } catch {
            this.state.health.denied = true
        }
    }

    async _retireRegistration(detail) {
        const old = this.userAgent
        this.userAgent = null
        this.sipRegistered = false
        this.token = null
        this._health("error", detail)
        try {
            await old?.disconnect()
        } catch { /* The socket may already be closed. */ }
    }

    async updateToken(force = false) {
        if (this.peers?.moving) return
        if (this.practice || !this.peers?.owner || this.session || !navigator.onLine || this.state.health.retrying) return
        // TelnyxRTC has no in-place token update: fetch a fresh login
        // token and re-initialize the client.
        const now = (new Date()).getTime()
        if (!force && now - this.lastTokenRefresh < 10000) {
            return
        }
        // A page restored from the back-forward cache has a new PhoneTabs instance.
        const peers = this.peers
        this.lastTokenRefresh = now
        this.state.health.retrying = true
        try {
            // Another tab can change the Odoo login while this tab still owns the old lock.
            const {scope} = await this.orm.call('connect.user', 'telnyx_phone_context')
            if (this.session || this.peers !== peers || !peers.owner) return
            const changed = _t("The phone account changed. Reload this tab before calling.")
            if (!scope || scope !== this.props.token_data.scope) {
                return await this._retireRegistration(changed)
            }
            const {token, error, sip_domain, scope: issuedFor} =
                await this.orm.call('connect.user', 'get_telnyx_client_token')
            if (this.session || this.peers !== peers || !peers.owner) return
            if (!token) {
                return await this._retireRegistration(error ||
                    _t("The web phone is disabled. Reload after checking your settings."))
            }
            if (issuedFor !== scope) return await this._retireRegistration(changed)
            this.token = token
            this.sipDomain = sip_domain
            this.sipRegistered = false
            if (this.userAgent) {
                const old = this.userAgent
                this.userAgent = null
                try {
                    await old.disconnect()
                } catch { /* The socket may already be closed. */ }
            }
            if (this.peers !== peers || !peers.owner) return
            this.initUserAgent()
        } catch (error) {
            if (this.peers !== peers || !peers.owner) return
            if (!this.session) {
                await this._retireRegistration(_t("Could not reach Odoo. Check your connection and retry."))
                // An Odoo restart fires no browser online event. A server reply
                // carries data and needs attention, so retry only a lost connection.
                if (!error?.data && this.peers === peers && peers.owner) this._scheduleRecovery(30000)
            }
        } finally {
            if (this.peers === peers) this.state.health.retrying = false
        }
    }

    initUserAgent() {
        const self = this
        if (!self.state.isActive) {
            return
        }
        if (self.practice) {
            self.userAgent = new PracticePhone(update => self._onTelnyxNotification(update))
            self._health("practice", _t("Local simulation. No Telnyx registration."))
            return
        }
        if (!navigator.onLine) return self._health("offline")
        if (!window.TelnyxWebRTC?.TelnyxRTC || !window.RTCPeerConnection || !window.isSecureContext) {
            return self._health("error", _t("Use a WebRTC browser over HTTPS. Reload if the phone failed to load."))
        }
        if (!self.token) return self._health("error", self.props.token_data.error)
        self._health("connecting")
        clearTimeout(self.registrationTimer)
        self.registrationTimer = setTimeout(() => {
            if (!self.sipRegistered) self._health("error", _t("No registration response. Check the network and retry."))
        }, 15000)

        const options = {
            login_token: self.token,
            // A cancelled close prompt must not hang up the call. pagehide
            // explicitly ends the actual media when this document leaves.
            hangupOnBeforeUnload: false,
            ringtoneFile: self._ringtoneFile(),
            ringbackFile: '/connect_telnyx/static/src/sounds/outgoing-call.mp3',
        }
        try {
            self.userAgent = new TelnyxWebRTC.TelnyxRTC(options)
            self.setIncomingVolume()
            self.userAgent.remoteElement = 'connect-telnyx-remote-audio'
            self.userAgent.enableMicrophone()
        } catch {
            return self._health("error", _t("The browser could not start the phone. Check WebRTC support."))
        }
        const client = self.userAgent
        // Leaving the page ended its calls. Resuming that session would report
        // them as lost or answer a surviving one without any call controls.
        client.clearReconnectToken()
        client.on('telnyx.socket.close', () => {
            // Telnyx can end the session without an error. The SDK stays offline then.
            if (client !== self.userAgent || client.hasAutoReconnect()) return
            self.sipRegistered = false
            self._health(navigator.onLine ? "reconnecting" : "offline")
            self._scheduleRecovery()
        })
        client.on('telnyx.ready', () => {
            if (client !== self.userAgent) return
            self.sipRegistered = true
            self._onTelnyxConnected()
        })

        self.userAgent.on('telnyx.error', (error) => {
            if (client === self.userAgent) self._onTelnyxError(error)
        })

        self.userAgent.on('telnyx.notification', (notification) => {
            if (client === self.userAgent) self._onTelnyxNotification(notification)
        })

        self.userAgent.connect().catch(() => {
            if (client === self.userAgent) self._health("error", _t("Telnyx could not be reached. Retry the connection."))
        })
    }

    _onTelnyxError(envelope) {
        const error = this._unwrapTelnyxError(envelope)
        const code = error && error.code
        // Call failures carry the call id; connection failures do not.
        const isCallError = Boolean(envelope && envelope.callId)
        const speaking = isCallError && this.lines.lines.get(envelope.callId)
        // A failure to start the media carries `recoverable` and ends the call.
        if (speaking?.accepted && envelope.recoverable === undefined && TELNYX_MICROPHONE_ERRORS.includes(code)) {
            // The running replacement reports its own failure once.
            if (!speaking.replacingMicrophone) this._replaceMicrophone(speaking, envelope)
            return
        }
        if (!isCallError && TELNYX_RECONNECTING_ERRORS.includes(code) && !error.fatal) {
            this.sipRegistered = false
            this._health(navigator.onLine ? "reconnecting" : "offline")
            return
        }
        if (!isCallError) {
            this.sipRegistered = false
            this._health("error", _t("Check the network and phone configuration."))
        }
        if (this.state.inCall && !this.session) {
            this.endCall()
        }
        if (!isCallError && TELNYX_CONNECTION_LOST_ERRORS.includes(code)) {
            this._recoverTelnyxConnection(envelope)
            return
        }
        const message = this.getTelnyxErrorMessage(envelope)
        if (message) {
            this.notifyError(message)
            const line = isCallError && this.lines.lines.get(envelope.callId)
            if (line) line.explained = true
        }
        // An unusable microphone is not fixed by a fresh token.
        if (!isCallError && envelope && envelope.recoverable !== false) {
            this.updateToken().catch((refreshError) => {
                console.error('Telnyx token refresh failed:', refreshError)
            })
        }
    }

    async _replaceMicrophone(line, envelope) {
        line.replacingMicrophone = true
        let replaced = false
        try {
            replaced = await replaceMicrophone(line.call)
        } catch { /* No other microphone is available. */ }
        line.replacingMicrophone = false
        if (!replaced && !line.ended) this.notifyError(this.getTelnyxErrorMessage(envelope))
    }

    _recoverTelnyxConnection(envelope) {
        if (this.connectionRecovering) {
            // The fresh client failed as well.
            this._notifyConnectionLost(envelope)
            return
        }
        this.connectionRecovering = true
        this.lastTokenRefresh = 0
        this.updateToken().catch((refreshError) => {
            console.error('Telnyx token refresh failed:', refreshError)
            this._notifyConnectionLost(envelope)
        })
    }

    _notifyConnectionLost(envelope) {
        if (this.closeConnectionError) {
            return
        }
        const error = this._unwrapTelnyxError(envelope)
        const message = [45001, 45003].includes(error && error.code)
            ? _t(
                "The phone lost its connection to Telnyx and could not " +
                "reconnect. It reconnects by itself when the network is " +
                "back; reload the page if it does not.")
            : this.getTelnyxErrorMessage(envelope)
        this.closeConnectionError = this.notifyError(message)
    }

    _onTelnyxConnected() {
        this.connectionRecovering = false
        clearTimeout(this.recoveryTimer)
        this._health("ready", _t("Registered with Telnyx."))
        // The phone is back: a "connection lost" error still on screen is
        // no longer true.
        if (this.closeConnectionError) {
            this.closeConnectionError()
            this.closeConnectionError = null
        }
    }

    _onBrowserOnline() {
        this.state.health.online = true
        if (this.practice || !this.peers?.owner) return
        this._health(this.sipRegistered ? "ready" : "reconnecting")
        this._scheduleRecovery()
        // Once the client has given up, the SDK no longer retries: rebuild
        // it when the network returns.
        if (this.connectionRecovering || this.closeConnectionError) {
            this.lastTokenRefresh = 0
            this.updateToken().catch((refreshError) => {
                console.error('Telnyx token refresh failed:', refreshError)
            })
        }
    }

    _scheduleRecovery(delay = 6500) {
        // Give the SDK time to reconnect before replacing its client.
        clearTimeout(this.recoveryTimer)
        this.recoveryTimer = setTimeout(() => {
            if (!this.session && !this.sipRegistered) this.updateToken(true)
        }, delay)
    }

    _onTelnyxNotification(notification) {
        if (notification.type !== 'callUpdate' || !notification.call) return
        const call = notification.call
        const line = this.lines.lines.get(call.id)
        if (!line) {
            if (call.state === 'ringing' && call.direction === 'inbound') this._handleIncoming(call)
            return
        }
        if (line.call !== call && !line.bindRecovery(call)) return
        switch (call.state) {
            case 'held':
                syncHold(this, line, true)
                break
            case 'active':
                this._closeAlert(line)
                if (!line.accepted) {
                    clearTimeout(line.answerTimeout)
                    line.accepted = true
                    line.started = Date.now()
                    startQuality(this, line)
                    if (!isCoachInvite(line)) watchRecording(this, line)
                    checkSupervision(this, line)
                    if (line === this.session) {
                        this.state.inIncoming = false
                        this.state.phone_status = this.status.accepted
                        this.createCallCounter()
                        this.setCallStatus('Answered')
                    }
                }
                syncHold(this, line, false)
                this._showLines()
                break
            case 'hangup':
            case 'destroy':
                // Our own hangup and an error already on screen need no second explanation.
                if (!this.practice && !line.accepted && !line.incoming && !line.closing &&
                    (!line.explained || call.sipCode)) this._notifyCallFailure(call).catch(() => {})
                this._finishLine(line)
                break
        }
    }

    _respondToSupervisor(action) {
        return respondToSupervision(this, action)
    }

    supervisionUnconfirmed() {
        this.notification.add(_t("Could not confirm the change. Check the supervision notice."), {type: "warning"})
    }

    supervisorAnswerUnavailable() {
        this.notification.add(_t("Could not confirm employee approval. The call was not answered."), {type: "warning"})
    }

    _showLines() {
        const second = this.lines.other
        this.state.roomStage = this.session?.room?.stage || null
        this.state.assistance = this.session?.assistance || null
        this.state.otherLine = second ? {
            number: second.number, waiting: !second.accepted, elapsed: second.elapsed,
            recording: second.capture?.state === "on",
        } : null
        this.state.hasConsultation = Boolean(second && this.consultation)
        this.state.canForward = Boolean(this.session?.accepted && this.session.incoming && !this.session.callback &&
                                        this.session.sid && !isCoachInvite(this.session) && !second)
    }

    _activate(line) {
        if (!this.lines.select(line)) return false
        showLineQuality(this, line)
        closeBriefing(this)
        this.destroyCallCounter()
        Object.assign(this.state, {
            isContactList: false, isForward: false, isTransfer: false,
            holdPending: false, forwardPending: false, showSecondDial: false, choices: [],
            isHeld: line.held, isMicrophoneMute: line.micMuted, capture: line.capture || null,
            callerId: line.callerId, callPhoneNumber: line.number, isPartner: line.isPartner,
            inIncoming: line.incoming && !line.accepted,
            phone_status: line.accepted ? this.status.accepted :
                line.incoming ? this.status.incoming : this.status.outgoing,
        })
        this.startCall()
        if (line.accepted) this.createCallCounter()
        this._showLines()
        return true
    }

    _finishLine(line) {
        const active = this.session === line
        if (!this.lines.remove(line)) return
        forgetSupervision(this, line)
        forgetRoom(line)
        if (active) showLineQuality(this, null)
        void finishQuality(this, line)
        this._closeAlert(line)
        if (!this.state.handoff) this._forgetConsultation()
        if (!active) {
            this._showLines()
            return
        }
        const survivor = this.lines.other
        if (survivor && this._activate(survivor)) {
            if (survivor.accepted && !this.state.handoff) {
                if (survivor.held) toggleHold(this)
                // A background resume keeps the microphone muted until selection.
                else syncHold(this, survivor, false)
            }
            return
        }
        this.state.phone_status = this.status.ended
        this.endCall()
    }

    _disconnect(line) {
        if (!line || line.ended) return
        // The SDK reports the hangup before disconnect() returns.
        line.closing = true
        line.disconnect()
        this._finishLine(line)
    }

    _switchLine() {
        const next = this.lines.other
        if (!next || this.state.handoff) return
        return withHeldLine(this, async () => {
            if (next !== this.lines.other) return
            if (!next.accepted) {
                return answerWithApproval(this, next, () => {
                    if (next === this.lines.other && this._activate(next)) this._answerLine(next)
                })
            }
            if (!this._activate(next)) return
            if (next.held) await toggleHold(this)
            else syncHold(this, next, false)
        })
    }

    _showSecondDial() {
        if (this.lines.other || this.state.switchPending) return
        this._onClickDialingPanel()
        this.state.showSecondDial = !this.state.showSecondDial
        this.state.secondNumber = ''
        this.state.choices = []
    }

    async _searchSecond(event) {
        const query = event.target.value.trim()
        this.state.secondNumber = query
        this.state.choices = []
        if (!query || !this.state.showSecondDial) return
        const current = () => query === this.state.secondNumber && this.state.showSecondDial
        try {
            const [employees, contacts] = await Promise.all([
                this.orm.call('connect.user', 'telnyx_transfer_directory', [query]),
                this.orm.call('connect.user', 'telnyx_transfer_contacts', [query]),
            ])
            if (!current()) return
            this.state.choices = employees.concat(contacts.map(c => ({
                id: 'p' + c.id, name: c.name, exten_number: c.phone_sanitized,
            }))).slice(0, 3)
        } catch {
            if (current()) this.notification.add(_t("Directory unavailable. Enter a number or try again."), {type: 'warning'})
        }
    }

    _confirmConference() {
        const first = this.session
        if (!this.props.token_data.hostConference || !first?.incoming || first.callback || !first.sid ||
            first.ended || this.practice || this.lines.other || this.state.switchPending) return
        this.dialog.add(ConfirmationDialog, {
            title: _t("Start conference"),
            body: _t("Move the caller into a conference? Let them know first. Recording rules still apply. Telnyx may charge for the room and invitations."),
            confirmLabel: _t("Start conference"),
            confirm: () => {
                if (first === this.session && !first.ended && !this.lines.other) return this._startConference(first)
            },
        })
    }

    _startConference(first) {
        return withHeldLine(this, async () => {
            try {
                const code = await this.orm.call("connect.channel", "telnyx_prepare_conference", [first.sid])
                if (first !== this.session || !first.held || first.ended || this.lines.other) return
                if (!/^\*97\*[0-9]{15}$/.test(code || "")) {
                    this.notifyError(_t("This line is no longer available for a conference."))
                    return
                }
                const room = {payload: {channel_sid: first.sid, code}, stage: "waiting", deadline: Date.now() + 48000}
                this.makeCall({phone: _t("Conference"), code, room})
                if (this.session?.room === room) watchRoom(this, this.session)
            } catch (error) {
                this.notifyError(error.data?.message || _t("Could not start the conference."))
            }
        })
    }

    _participants() {
        const line = this.session
        const room = line?.room
        if (!room || line.ended || line.held || room.close) return
        room.close = this.dialog.add(Participants, {
            perform: (...args) => runRoomCommand(this, line, room, ...args),
        }, {onClose: () => { room.close = null }})
    }

    _dialSecond(number) {
        const query = this.state.secondNumber
        const current = () => this.state.showSecondDial && query === this.state.secondNumber
        const phone = String(number || query).replace(/[().\s-]/g, '')
        if (!/^(?:[+][1-9][0-9]{6,14}|[0-9]{1,18})$/.test(phone) || this.lines.other) {
            this.notification.add(_t("Enter an extension or a full international number."), {type: 'warning'})
            return
        }
        return withHeldLine(this, async () => {
            if (!current()) return
            const first = this.session
            let code = false
            if (first?.incoming && !first.callback && first.sid) {
                try {
                    code = await this.orm.call('connect.channel', 'telnyx_prepare_consultation',
                        [{channel_sid: first.sid, number: phone}])
                } catch (error) {
                    this.notifyError(error.data?.message || _t("Could not start the consultation."))
                    return
                }
            }
            const destination = !code && /^[0-9]{9,}$/.test(phone) ? await this._longDestination(phone) : phone
            if (!destination || !current() || first.ended || this.session !== first || !first.held || this.lines.other) return
            this.makeCall({phone: destination, code})
            if (code && this.session && first !== this.session) {
                this.consultation = {first, second: this.session, payload: {code, channel_sid: first.sid}}
                this._showLines()
                this._watchConsultation(this.consultation)
            }
        })
    }

    _forgetConsultation() {
        clearTimeout(this.consultTimer)
        this.consultation = null
        this.state.hasConsultation = false
        this.state.canComplete = false
    }

    async _watchConsultation(pair) {
        if (pair !== this.consultation || this.state.handoff) return
        try {
            const stage = await this.orm.call('connect.channel', 'telnyx_consultation_status', [pair.payload])
            if (pair !== this.consultation || this.state.handoff) return
            this.state.canComplete = stage === 'ready'
            if (stage !== 'dialing') return
        } catch {
            if (pair !== this.consultation) return
        }
        this.consultTimer = setTimeout(() => this._watchConsultation(pair), 1200)
    }

    _cancelConsultation() {
        if (this.consultation && !this.state.handoff) this._disconnect(this.consultation.second)
    }

    async _completeConsultation() {
        const pair = this.consultation
        if (!pair || !this.state.canComplete || this.state.handoff || this.state.switchPending ||
            this.state.holdPending || pair.first.ended || pair.second.ended) return
        if (this.session !== pair.second) await this._switchLine()
        if (this.session !== pair.second || !pair.first.held || pair.second.held ||
            pair !== this.consultation || this.state.handoff) return
        this.state.handoff = true
        try {
            await this.orm.call('connect.channel', 'telnyx_complete_consultation', [pair.payload])
            const deadline = Date.now() + 23000
            while (Date.now() < deadline) {
                await new Promise(resolve => setTimeout(resolve, 900))
                let stage
                try {
                    stage = await this.orm.call('connect.channel', 'telnyx_consultation_status', [pair.payload])
                } catch {
                    // The transfer continues on the server. Retry only the status read.
                    continue
                }
                if (['connected', 'ended'].includes(stage)) {
                    this.notification.add(_t("Transfer completed."), {type: 'success'})
                    return
                }
                if (stage === 'failed') break
            }
            this.notifyError(_t("Could not confirm transfer. Check the original line."))
        } catch (error) {
            this.notifyError(error.data?.message || _t("Could not confirm transfer. Check the original line."))
        } finally {
            this.state.handoff = false
            this._forgetConsultation()
            if (this.session === pair.first && !pair.first.ended && pair.first.held) await toggleHold(this)
        }
    }

    async _notifyCallFailure(call) {
        // Explain why an outbound call never got connected (ADR-040):
        // without this, a billing-blocked Telnyx account looks exactly
        // like a random call drop.
        // The SDK labels every local teardown before the answer as USER_BUSY,
        // including a lost connection. Only the carrier supplies a SIP code.
        const lost = call.cause === 'USER_BUSY' && !call.sipCode && !this.sipRegistered
        const cause = lost ? '' : call.cause || ''
        if (['ORIGINATOR_CANCEL', 'NORMAL_CLEARING', 'PURGE'].includes(cause)) {
            // The user hung up before the answer — nothing to explain.
            return
        }
        const sipCode = call.sipCode ? String(call.sipCode) : ''
        const causeMessages = {
            USER_BUSY: _t('The number you dialed is busy.'),
            CALL_REJECTED: _t('The call was rejected.'),
            UNALLOCATED_NUMBER: _t('Number not found or not routable.'),
            INVALID_NUMBER_FORMAT: _t('Invalid number format.'),
            NO_ANSWER: _t('No answer.'),
            NO_USER_RESPONSE: _t('No answer.'),
        }
        const message = causeMessages[cause] ||
            [cause || _t('The call could not be connected.'), sipCode && `(SIP ${sipCode})`].filter(Boolean).join(' ')
        this.notification.add(message, {title: _t('Call failed'), type: 'warning'})
        if (sipCode === '404' || cause === 'UNALLOCATED_NUMBER') {
            // The ambiguous "not found" case: confirm against the account
            // balance server-side before blaming the dialed number.
            const res = await this.orm.call(
                'connect.settings', 'telnyx_check_call_failure', [],
                {cause, sip_code: sipCode})
            if (res && res.balance_blocked) {
                this.notification.add(res.message, {
                    title: _t('Calls blocked'), type: 'danger', sticky: true,
                })
            }
        }
    }

    _handleIncoming(call) {
        if (this.lines.full || this.state.handoff || this.state.switchPending || this.state.forwardPending ||
            (this.session && !this.session.accepted)) {
            call.hangup()
            return
        }
        const line = this.lines.attach(call)
        if (!line) return
        this._ringAlert(line)
        if (this.session) {
            this.state.showSecondDial = false
            this.state.isDisplay = true
            this.bus.trigger('busTraySetState', {isDisplay: true, inCall: true})
            this._onClickDialingPanel()
            this._showLines()
        } else {
            this.state.isDisplayLastState = this.state.isDisplay
            this._activate(line)
            if (!isCoachInvite(line) && line.headers.get('autoAnswer') === 'yes') this._onClickAcceptIncoming()
        }
        if (isCoachInvite(line)) checkSupervision(this, line)
        // A webhook may see contacts hidden from this employee.
        if (!this.practice) this._resolveCaller(line)
    }

    _ringtoneFile() {
        return this.state.isSoundMute ? undefined : '/connect_telnyx/static/src/sounds/incoming-call.mp3'
    }

    setIncomingVolume() {
        // The SDK reads this property on each invite and reuses an audio
        // element across calls, even if the next invite has no ringtone file.
        if (this.userAgent) this.userAgent.ringtoneFile = this._ringtoneFile()
        const audio = document.getElementById('_ringtone')
        if (audio) audio.muted = Boolean(this.state.isSoundMute)
    }

    _unwrapTelnyxError(error) {
        // The client reports failures wrapped in an envelope:
        // {error, callId, sessionId, recoverable}.
        while (error && error.error) {
            error = error.error
        }
        return error
    }

    getTelnyxErrorMessage(error) {
        error = this._unwrapTelnyxError(error)
        const name = error && (error.name || error.code)
        if (name === 'MEDIA_MICROPHONE_PERMISSION_DENIED' || name === 42001
                || name === 'NotAllowedError') {
            return _t(
                "The browser did not grant access to the microphone. Allow it " +
                "for this site (an insecure http:// page never gets it) and " +
                "call again.")
        }
        if (name === 'NotFoundError') {
            return _t("No microphone was found on this device.")
        }
        const description = error && (error.description || error.message)
        return description
            ? sprintf(_t("Phone error: %s"), description)
            : _t("The phone call could not be started.")
    }

    makeCall(props) {
        if (this.lines.full || (this.session && !this.session.held)) return
        if (!this.practice && (!this.sipRegistered || !navigator.onLine)) {
            this.notification.add(_t("Phone is not registered. Open Phone checks to reconnect."), {type: "warning"})
            return
        }
        const phone = String(props.phone)
        const route = props.code || phone
        const destination = this.sipDomain && !route.startsWith('sip:')
            ? 'sip:' + route + '@' + this.sipDomain : route
        try {
            const call = this.userAgent.newCall({
                destinationNumber: destination, audio: microphoneConstraints(this.props.token_data.micFilter), video: false,
                remoteElement: this.lines.nextAudioId(),
                ...(props.voiceTicket && {customHeaders: [{name: "X-Connect-Voice", value: props.voiceTicket}]}),
            })
            const line = this.lines.attach(call, phone)
            if (line && props.room) line.room = props.room
            if (line && props.voiceTicket) line.voiceRequested = true
            if (!line || !this._activate(line)) {
                if (line) this.lines.remove(line)
                call.hangup()
                return
            }
            if (!line.room) this._resolveCaller(line)
        } catch (error) {
            this.notifyError(this.getTelnyxErrorMessage(error))
            if (!this.session) this.endCall()
        }
    }

    startCall() {
        this.state.health.busy = true
        this.state.inCall = true
        this.state.isDialingPanel = true
        this.state.isContacts = false
        this.state.isFavorites = false
        this.state.isCalls = false
        this.state.isDisplay = true
        this.state.isKeypad = false
        this.bus.trigger('busTraySetState', {isDisplay: this.state.isDisplay, inCall: this.state.inCall})
    }

    async endCall() {
        closeBriefing(this)
        this.state.health.busy = false
        this.state.controlledBy = ""
        this.state.capture = null
        this.state.isHeld = false
        this.state.holdPending = false
        this.state.forwardPending = false
        this.state.canForward = false
        this.state.roomStage = null
        this.state.assistance = null
        this.state.inCall = false
        this.state.isDisplay = this.state.isDisplayLastState
        this.state.isContactList = false
        this.state.isDialingPanel = false
        this.state.inIncoming = false
        this.state.isKeypad = this.lastActiveTab === this.tabs.phone
        this.state.isContacts = this.lastActiveTab === this.tabs.contacts
        if (this.state.isContacts) {
            this.bus.trigger('busContactSetState', {isContact: true, isContactMode: true, restore: true})
        }
        this.state.isFavorites = this.lastActiveTab === this.tabs.favorites
        this.state.isCalls = this.lastActiveTab === this.tabs.calls
        this.state.isTransfer = false
        this.state.isForward = false
        this.state.otherLine = null
        this.state.showSecondDial = false
        this.state.choices = []
        this.state.isMicrophoneMute = false
        this.state.isPartner = false
        this.state.isWhatsapp = false
        this.state.callerId = {}
        this.state.phoneNumber = ''
        this.state.normalized = ''
        this.state.xPhoneInfoDisplay = ''
        this.phoneInput.el.value = this.state.phoneNumber
        this.bus.trigger('busTraySetState', {isDisplay: this.state.isDisplay, inCall: this.state.inCall})
        this.state.activeTab = this.lastActiveTab
        if (this.lastActiveTab === this.tabs.calls) {
            this.getCalls()
        }
        this.destroyCallCounter()
        this.state.xTransferTo = ''
        this.state.xTransferInfo = ''
        this.state.xTransferPartner = false
        if (this.connectionRecovering && navigator.onLine) this.updateToken(true)
        // A short network loss during the call clears the registration, but the
        // SDK reports ready again only if its socket was replaced.
        else if (!this.practice && this.userAgent && !this.sipRegistered && navigator.onLine) this._scheduleRecovery()
    }

    _openPartner(id) {
        this.action.doAction({
            res_id: id,
            res_model: 'res.partner',
            target: 'current',
            type: 'ir.actions.act_window',
            views: [[false, 'form']],
        })
    }

    async _resolveCaller(line) {
        try {
            const {partner, employee} = await this.orm.call('connect.user', 'telnyx_caller', [line.number])
            if (line.ended) return
            line.isPartner = Boolean(partner)
            line.callerId = partner ? this.computePartnerData(partner, line.number) :
                employee ? this.computeUserData(employee, line.number) : {phoneNumber: line.number}
            if (this.session === line) {
                this.state.isPartner = line.isPartner
                this.state.callerId = line.callerId
            }
        } catch {
            // The number is sufficient for call control if the directory is unavailable.
        }
    }

    computePartnerData(partner, phoneNumber) {
        return {
            partnerId: partner.id,
            partnerName: partner.name,
            partnerIconUrl: this.computePartnerIconUrl(partner.id),
            partnerUrl: this.computePartnerUrl(partner.id),
            phoneNumber: phoneNumber,
        }
    }

    computePartnerUrl(partnerId) {
        return `/web#id=${partnerId}&model=res.partner&view_type=form`
    }

    computePartnerIconUrl(partnerId) {
        return `/web/image?model=res.partner&field=avatar_128&id=${partnerId}`
    }

    computeUserData(user, phoneNumber) {
        return {
            partnerId: user.id,
            partnerName: user.name,
            partnerIconUrl: this.computeUserIconUrl(user.user[0]),
            phoneNumber: phoneNumber,
        }
    }

    computeUserIconUrl(userId) {
        return `/web/image?model=res.users&field=avatar_128&id=${userId}`
    }

    createCallCounter() {
        this.destroyCallCounter()
        const tick = () => {
            this.state.callDurationTime = this.session?.elapsed || ''
            if (this.state.otherLine) this.state.otherLine.elapsed = this.lines.other?.elapsed || ''
        }
        tick()
        this.callDurationTimerInstance = setInterval(tick, 1000)
    }

    destroyCallCounter() {
        const self = this
        self.state.callDurationTime = ''
        clearInterval(self.callDurationTimerInstance)
    }

    setLastActiveTab() {
        this.lastActiveTab = this.state.activeTab
    }

    toggleDisplay() {
        if (this.mini.root) return this.mini.close()
        if (this.state.remote) {
            this.state.isDisplay = !this.state.isDisplay
            this.bus.trigger("busTraySetState", {isDisplay: this.state.isDisplay, inCall: true})
            return
        }
        if (this.state.isActive) {
            this.state.isDisplay = !this.state.isDisplay
            if (this.state.inCall) {
                this._onClickDialingPanel()
                this.bus.trigger('busTraySetState', {isDisplay: this.state.isDisplay, inCall: this.state.inCall})
            } else {
                setFocus(this.phoneInput.el)
            }
        } else {
            this.notify('Missing configs! Check "User / Preferences"!', {sticky: false})
        }
    }

    getCalls() {
        this.bus.trigger('busCallsGetCalls')
    }

    async _showNumberCard(number, partner = false, country = '') {
        if (!number || String(number).startsWith('*')) return
        const line = this.session
        const other = this.lines.other
        const request = this.cardRequest = Symbol()
        const remote = this.state.remote?.id
        const current = () => this.session === line && this.lines.other === other && this.state.remote?.id === remote
        const card = await this.orm.call('connect.user', 'telnyx_number_card', [number, partner, country])
        if (this.cardRequest !== request || !current()) return
        const displayed = this.state.isDisplay
        this.state.isDisplay = false
        this.dialog.add(NumberCard, {card, busy: Boolean(this.session),
            call: phone => this.prepareCall({phone}),
        }, {onClose: () => { if (current()) this.state.isDisplay = displayed }})
    }

    _countryChanged(event) {
        this.state.country = event.target.value
        this._updateQuery()
    }

    _choosePhone() {
        return this._dialInput(true)
    }

    _onClickMakeCall() {
        return this._dialInput(false)
    }

    get canCheckVoice() {
        return Boolean(this.props.token_data.voiceCheck && this.peers?.owner && !this.practice &&
            !this.session && !this.state.remote && !this.state.switchPending && !this.state.handoff &&
            !this.choosingDevice && !this.state.inIncoming && this.sipRegistered)
    }

    async _callWithVoiceCheck() {
        const {phoneNumber: input, country} = this.state
        if (!this.canCheckVoice || !input || this.state.pendingNumber) return
        this.state.pendingNumber = true
        try {
            const number = await this.orm.call("connect.user", "telnyx_normal_number", [input, country])
            if (!this.canCheckVoice || input !== this.state.phoneNumber || country !== this.state.country) return
            if (!/^\+[1-9]\d{6,14}$/.test(number)) {
                this.notification.add(_t("Use an external number with a country code."), {type: "warning"})
                return
            }
            this.dialog.add(ConfirmationDialog, {
                title: sprintf(_t("Call %s with a voice check?"), number),
                body: _t("Confirm you have permission for Telnyx to analyze the other person's speech. Charges may apply. The call continues even if the check is unavailable. The result cannot confirm identity."),
                confirmLabel: _t("I have permission, call"),
                confirm: () => this._confirmVoiceCheck(input, number, country),
            })
        } catch (error) {
            this.notification.add(error.data?.message || _t("Check the number and try again."), {type: "warning"})
        } finally {
            this.state.pendingNumber = false
        }
    }

    async _confirmVoiceCheck(input, number, country) {
        const current = () => this.canCheckVoice && input === this.state.phoneNumber && country === this.state.country
        if (!current() || this.state.pendingNumber) return
        this.state.pendingNumber = true
        try {
            const voiceTicket = await this.orm.call("connect.user", "telnyx_request_voice_check", [number, true])
            if (!voiceTicket || !current()) return
            this.state.isContactList = false
            this.state.isDisplayLastState = this.state.isDisplay
            this.state.callPhoneNumber = number
            this.makeCall({phone: number, voiceTicket})
            if (this.session && input === this.state.phoneNumber) {
                this.state.phoneNumber = ""
                this.phoneInput.el.value = ""
            }
        } finally {
            this.state.pendingNumber = false
        }
    }

    async _dialInput(choose) {
        if (this.peers?.moving) return
        const {phoneNumber: input, country} = this.state
        if (this.state.pendingNumber || this.session) return
        if (!input || /[^+0-9*#().\s-]/.test(input)) {
            this.phoneInput.el?.focus()
            this.notification.add(_t("Enter a number or choose a contact."), {type: 'info'})
            return
        }
        this.state.pendingNumber = true
        try {
            const phone = await this.orm.call('connect.user', 'telnyx_normal_number', [input, country])
            if (this.session || input !== this.state.phoneNumber || country !== this.state.country) return
            this.state.callPhoneNumber = phone
            await this.prepareCall({phone, choose})
            if (this.session && input === this.state.phoneNumber) {
                this.state.phoneNumber = ''
                this.phoneInput.el.value = ''
            }
        } catch (error) {
            this.notification.add(error.data?.message || _t("The number could not be dialed."), {type: 'warning'})
        } finally {
            this.state.pendingNumber = false
        }
    }

    _onClickContactCall(phoneNumber) {
        this.prepareCall({phone: phoneNumber})
    }

    _onClickPhone(ev) {
        this.state.isForward = false
        this.state.isTransfer = false
        this.state.activeTab = this.tabs.phone
        this.setLastActiveTab()
        if (this.state.inCall) {
            this.state.isKeypad = false
            this.state.isDialingPanel = true
        } else {
            this.state.isKeypad = true
            this.state.isDialingPanel = false
        }
        this.state.isContacts = false
        this.state.isCalls = false
        this.state.isFavorites = false
        setFocus(this.phoneInput.el)
    }

    _onClickContacts(ev) {
        this.state.isForward = false
        this.state.isTransfer = false
        this.state.activeTab = this.tabs.contacts
        this.setLastActiveTab()
        this.bus.trigger('busContactSetState', {isContact: true, isContactMode: true})
        this.state.isKeypad = false
        this.state.isContacts = true
        this.state.isContactList = false
        this.state.isFavorites = false
        this.state.isCalls = false
        this.state.isDialingPanel = false
    }

    _onClickClose() {
        this.state.isDisplay = false
        this.bus.trigger('busTraySetState', {isDisplay: false, inCall: Boolean(this.state.inCall || this.state.remote)})
    }

    _openAgenda() {
        this._onClickClose()
        return this.action.doAction("connect_telnyx.action_telnyx_agenda")
    }

    _onClickFavorites(ev) {
        this.state.isTransfer = false
        this.state.isForward = false
        this.state.activeTab = this.tabs.favorites
        this.setLastActiveTab()
        this.state.isKeypad = false
        this.state.isContacts = false
        this.state.isContactList = false
        this.state.isFavorites = true
        this.state.isCalls = false
        this.state.isDialingPanel = false
    }

    _onClickHistory(ev) {
        this.state.isForward = false
        this.state.isTransfer = false
        this.state.activeTab = this.tabs.calls
        this.setLastActiveTab()
        this.state.isKeypad = false
        this.state.isContacts = false
        this.state.isContactList = false
        this.state.isFavorites = false
        this.state.isCalls = true
        this.state.isDialingPanel = false
        this.getCalls()
    }

    _onClickDialingPanel(ev) {
        this.state.isFavorites = false
        this.state.isContactList = false
        this.state.isCalls = false
        this.state.activeTab = this.tabs.phone
        this.state.isContacts = false
        this.state.isTransfer = false
        this.state.isForward = false
        this.state.isKeypad = false
        this.state.isDialingPanel = true
    }

    _onClickKeypad(ev) {
        this.state.isFavorites = false
        this.state.isContactList = false
        this.state.isCalls = false
        this.state.showSecondDial = false
        this.state.activeTab = this.tabs.phone
        this.state.isContacts = false
        this.state.isTransfer = false
        this.state.isForward = false
        this.state.isKeypad = true
        this.state.isDialingPanel = false
        setFocus(this.phoneInput.el)
    }

    _onClickTransfer(ev) {
        this.state.isFavorites = false
        this.state.isContactList = false
        this.state.isCalls = false
        if (this.state.isTransfer) return
        this.state.isForward = false
        this.state.isKeypad = false
        this.state.isDialingPanel = false
        this.state.isContacts = true
        this.state.isTransfer = true
        this.bus.trigger('busContactSetState', {isTransfer: true, isContactMode: true})
    }

    _onClickForward(ev) {
        this.state.isFavorites = false
        this.state.isContactList = false
        this.state.isCalls = false
        this.state.showSecondDial = false
        if (this.state.isForward) {
            this._onClickDialingPanel()
            return
        }
        this.state.isTransfer = false
        this.state.isKeypad = false
        this.state.isDialingPanel = false
        this.state.isForward = true
        this.state.isContacts = true
        this.bus.trigger('busContactSetState', {isForward: true, isContactMode: true})
    }

    _record(start) {
        if (this.state.remote) return this.peers.command(start ? "record" : "stopRecording")
        return setRecording(this, start)
    }

    _onClickHold() {
        if (this.state.switchPending || this.state.forwardPending || this.state.handoff) return
        return toggleHold(this)
    }

    notifyHoldError() {
        this.notification.add(_t("Could not change the hold status. Check the call and try again."),
                              {type: "warning"})
    }

    _onClickMicrophoneMute() {
        if (!this.session || this.state.isHeld || this.state.holdPending || this.state.switchPending) return
        this.session.micMuted = !this.state.isMicrophoneMute
        this.session.mute(this.session.micMuted)
        this.state.isMicrophoneMute = this.session.micMuted
    }

    _onClickSoundMute() {
        this.state.isSoundMute = !this.state.isSoundMute
        localStorage.setItem('connect_is_sound_mute', String(this.state.isSoundMute))
        this.setIncomingVolume()
    }

    _onClickEndCall() {
        if (this.state.remote) {
            if (this.state.remote.mine) this.peers.command("end")
            else if (!this.state.isDisplay) this.toggleDisplay()
            return
        }
        this._disconnect(this.session)
        if (!this.session && this.lastActiveTab === this.tabs.phone) setFocus(this.phoneInput.el)
    }

    _onClickAcceptIncoming() {
        if (!this.session || !this.state.inIncoming) return
        const line = this.session
        return answerWithApproval(this, line, () => this._answerLine(line))
    }

    _answerLine(line) {
        if (this.session !== line || !this.state.inIncoming || line.ended || line.accepted) return
        this.state.inIncoming = false
        this.state.phone_status = this.status.connecting
        const failed = () => {
            if (line.ended || line.accepted) return
            this.notification.add(_t("Could not answer the call. Check the phone connection."), {type: 'warning'})
            this._disconnect(line)
        }
        line.answerTimeout = setTimeout(failed, 10000)
        line.accept(this.lines.other, this.props.token_data.micFilter).catch(failed)
    }

    _onClickRejectIncoming() {
        this._disconnect(this.session)
    }

    _onClickKeypadButton(ev) {
        const key = ev.currentTarget.dataset.key
        if (this.state.inCall) {
            this.sendDTMF(key)
        } else {
            this.phoneInput.el.value += key
            this._updateQuery()
        }
        this.phoneInput.el.focus()
    }

    _onClickBackSpace() {
        setFocus(this.phoneInput.el)
        this.phoneInput.el.value = this.phoneInput.el.value.slice(0, -1)
        this._updateQuery()
    }

    _onPhoneInput(ev) {
        if (!this.state.inCall) return this._updateQuery()
        // Send the typed character. A keyup event reports "3" when Shift is released
        // before "#", and mobile keyboards often report no key at all.
        for (const key of ev.data || '') this.sendDTMF(key)
        ev.target.value = ''
    }

    _updateQuery() {
        if (this.state.inCall) return
        const number = this.state.phoneNumber = this.phoneInput.el.value
        this.state.normalized = ''
        this.state.isContactList = number.length > 0 && !number.startsWith('*')
        this.bus.trigger('busContactSetState', {isContact: true})
        if (this.state.isContactList) this.searchContacts(number)
    }

    get showDigits() {
        return this.state.inCall || !/[^+0-9*#().\s-]/.test(this.state.phoneNumber)
    }

    sendDTMF(key) {
        if (!this.session?.accepted || this.state.isHeld || this.state.holdPending || this.state.switchPending) return
        const validDTMF = ['0', '1', '2', '3', '4', '5', '6', '7', '8', '9', '*', '#']
        if (validDTMF.includes(key)) {
            this.session.sendDigits(key)
        }
    }


    _onEnterPhoneNumber(ev) {
        if (this.state.inCall) return
        if (this.state.phoneNumber !== ev.target.value) this._updateQuery()
        if (ev.key === "Enter") return this._onClickMakeCall()
    }

    get callerContactNumber() {
        return contactNumber(this.state.callerId.phoneNumber)
    }

    async _createPartner() {
        // Snapshot both the line and its number before any async work.
        const line = this.session
        const phone = this.callerContactNumber
        const context = {}
        if (phone) {
            context.default_phone = phone
            context.default_name = `Partner ${phone}`
        }
        if (line?.accepted && !this.practice) {
            const identity = line.incoming ? {channel_sid: line.sid} : {rtc_id: line.call.id}
            const id = await this.orm.call('connect.user', 'telnyx_contact_call', [identity])
            if (id) context.connect_call_id = id
        }
        this.action.doAction({
            context,
            res_model: 'res.partner',
            target: 'new',
            type: 'ir.actions.act_window',
            views: [[false, 'form']],
        })
    }
}
