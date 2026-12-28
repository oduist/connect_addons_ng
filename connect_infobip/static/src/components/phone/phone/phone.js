/** @odoo-module **/
"use strict"
import {ConnectBrand} from "@connect/components/brand/brand"
import { loadAssets } from "@web/core/assets";
const loadJS = url => loadAssets({jsLibs: [url]});
import {useService} from "@web/core/utils/hooks"
import {Calls} from "@connect/components/calls/calls"
import {Favorites} from "@connect_infobip/components/phone/favorites/favorites"
import {Contacts} from "@connect_infobip/components/phone/contacts/contacts"
import {dialTone, setFocus} from "@connect_infobip/js/utils"
const { Component } = owl;
const { useState } = owl.hooks;
const { useRef } = owl.hooks;
const { onWillStart } = owl.hooks;
const { onMounted } = owl.hooks;
import {debounce as useDebounced} from "@web/core/utils/timing"
import {user} from "@connect/utils/client"

const uid = user.userId
const TOKEN_RETRY_DELAY = 15000
const TOKEN_RETRY_MAX_DELAY = 300000
// The SDK confirms its own hangup within 3 seconds.
const HANGUP_TIMEOUT = 4000
// Reported by the SDK for calls that ended normally.
const QUIET_HANGUPS = ['NO_ERROR', 'NORMAL_HANGUP', 'ANSWERED_ELSEWHERE', 'CANCELLED']

function dialNumber(value) {
    return value
        // Invisible direction marks come along with numbers copied from other apps.
        .replace(/[\u200e\u200f\u202a-\u202e\u2066-\u2069]/g, '')
        // The zero of +44 (0)20 is dialed only inside the country. Italy keeps it.
        .replace(/^(\s*(?:\+|00)(?!\s*39)[\d\s.-]*)\(0\)/, '$1')
        .replace(/[().\s-]/g, '')
}

// Thin adapter exposing a Twilio-Device-like session API on top of an
// infobip-rtc Call (ApplicationCall / IncomingApplicationCall), so the
// phone logic ported from connect_twilio stays close to the original.
// The server-side legs carry From/CallerName/Partner/autoAnswer in the
// incoming event's customData (ADR-036).
class InfobipSession {
    constructor(call, customData = {}) {
        this.call = call
        this.handlers = {}
        this.accepted = false
        this.ended = false
        // Dialed or answered here, so a failure concerns this user.
        this.engaged = false
        this.incoming = false
        this.finished = new Promise((resolve) => { this._resolveFinished = resolve })
        this.customParameters = new Map()
        for (const [name, value] of Object.entries(customData || {})) {
            this.customParameters.set(name, value)
        }
        let from = ''
        try {
            from = (typeof call.from === 'function' ? call.from() : call.from) || ''
        } catch (e) {
            from = ''
        }
        this.parameters = {From: from}
        call.on('established', (event) => {
            this._attachStream(event)
            if (!this.accepted) {
                this.accepted = true
                this._emit('accept', event)
            }
        })
        call.on('early-media', (event) => this._attachStream(event))
        call.on('hangup', (event) => {
            if (!this.ended) {
                this.ended = true
                this._resolveFinished()
                this._emit(this.accepted ? 'disconnect' : 'cancel', event)
            }
        })
        // Not the end of the call: the SDK reports fatal errors as a hangup.
        call.on('error', (event) => console.warn('Infobip call error:', event))
    }

    _attachStream(event) {
        const audio = document.getElementById('connect-infobip-remote-audio')
        if (audio && event && event.stream) {
            audio.srcObject = event.stream
        }
    }

    on(event, callback) {
        this.handlers[event] = callback
    }

    _emit(event, data) {
        if (this.handlers[event]) this.handlers[event](data)
    }

    accept() {
        this.engaged = true
        this.call.accept()
    }

    reject() {
        if (typeof this.call.decline === 'function') {
            this.call.decline()
        } else {
            this.call.hangup()
        }
    }

    disconnect() {
        this.call.hangup()
    }

    // The SDK media methods are asynchronous and reject when they fail.
    mute(flag = true) {
        return this.call.mute(flag)
    }

    unmute() {
        return this.call.mute(false)
    }

    sendDigits(key) {
        return this.call.sendDTMF(key)
    }

    sendDTMF(sequence) {
        return this.call.sendDTMF(sequence)
    }

    refer(destination) {
        console.warn('Transfer is not supported by the Infobip web phone yet.', destination)
    }
}

export class Phone extends Component {
    static template = 'connect_infobip.phone'
    static props = {
        bus: Object,
        token_data: Object
    }

    static components = {ConnectBrand, Calls, Contacts, Favorites}

    constructor() {
        super(...arguments)
        this.bus = this.props.bus
        this.token = this.props.token_data.token
        this.callsConfigId = this.props.token_data.calls_config_id
        this.viaRest = this.props.token_data.via_rest
        this.tokenExpiration = this.props.token_data.expiration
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
        this.title = 'Connect Phone'
        this.state = useState({
            isActive: true,
            isDisplay: false,
            isDisplayLastState: false,
            isMicrophoneMute: false,
            isSoundMute: localStorage.getItem('connect_is_sound_mute') === 'true',
            isKeypad: true,
            isContacts: false,
            isFavorites: false,
            isCalls: false,
            isPartner: false,
            isTransfer: false,
            isForward: false,
            isCallForwarded: false,
            isDialingPanel: false,
            inCall: false,
            inIncoming: false,
            isContactList: false,
            isWhatsapp: false,
            phoneNumber: '',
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
        this.session = null
        this.closingSession = null
        // True while Odoo places a call through the REST API.
        this.isOriginating = false
        this.userAgent = null
        this.call_id = null
        this.call_popup_is_enabled = false
        this.call_popup_is_sticky = false
        this.phone_ring_volume = 70
        this.attended_transfer_sequence = '*7'
        this.disconnect_call_sequence = '**'
        // Move Phone
        this.mousePosition = {}
        this.offset = [0, 0]
        this.isDown = false
        this.phoneRoot = useRef("phone-root")
        this.phoneHeader = useRef("phone-header")
        // BroadcastChannel
        this.bc = new BroadcastChannel("connect")
        this.contactSearch = 'all'
        this.id = Math.floor(Math.random() * 1000000)
        this.windows = [this.id]
        this.sipSessions = []
        this.lastTokenRefresh = 0
        this.refreshAfterCall = false
        this.tokenRefreshTimer = null
        this.tokenRetryTimer = null
        this.tokenRetryDelay = TOKEN_RETRY_DELAY
        this.ringtoneAudio = null
    }

    setup() {
        super.setup()
        this.orm = useService('orm')
        this.action = useService('action')
        this.notification = useService("notification")

        this.notify = (message, {title = 'Connect', sticky = null, type = 'info'}) => {
            if (sticky === null) {
                sticky = this.call_popup_is_sticky
            }
            if (this.call_popup_is_enabled) {
                this.notification.add(message, {title, sticky, type})
            }
        }

        this.debounceSearchPhoneNumber = useDebounced(() => this._searchPhoneNumber(), 400)

        onWillStart(async () => {
            await loadJS('/connect_infobip/static/src/lib/infobip.rtc.js')

            // EVENTS
            this.bus.addEventListener('busPhoneMakeCall', ({detail}) => this.prepareCall(detail))

            this.bus.addEventListener('busPhoneMakeForward', ({detail}) => this._busPhoneMakeForward(detail))

            this.bus.addEventListener('busPhoneToggleDisplay', ({detail}) => this._busPhoneToggleDisplay(detail))

            this.bus.addEventListener('busPhoneHangUp', ({detail}) => this._busPhoneHangUp(detail))

            window.addEventListener("beforeunload", (event) => {
                if (this.session) {
                    event = event || window.event
                    const message = "You're in call! Are you sure you want to close?"
                    if (event) {
                        event.returnValue = message
                    }
                    return message
                }
            })

            window.addEventListener("unload", (event) => {
                if (this.session) {
                    const params = {id: this.id, action: 'pop'}
                    this.bc.postMessage({event: 'tbcSipSession', params})
                    this.bc.postMessage({event: "tbcCloseTab", params: {id: this.id}})
                    this.session.disconnect()
                }
            })
        })

        onMounted(() => {
            this.initUserAgent()

            const phoneRoot = this.phoneRoot.el
            this.phoneHeader.el.addEventListener("mousedown", function (e) {
                if (e.target.closest("button")) return
                self.isDown = true
                self.offset = [
                    phoneRoot.offsetLeft - e.clientX,
                    phoneRoot.offsetTop - e.clientY
                ]
            }, true)

            document.addEventListener("mouseup", function () {
                self.isDown = false
            }, true)

            document.addEventListener("mousemove", function (event) {
                if (self.isDown) {
                    event.preventDefault()
                    self.mousePosition = {
                        x: event.clientX,
                        y: event.clientY
                    }
                    const px = self.mousePosition.x + self.offset[0]
                    const py = self.mousePosition.y + self.offset[1]
                    const cx = document.documentElement.clientWidth
                    const cy = document.documentElement.clientHeight

                    let left = px < 10 ? 0 : px
                    left = left + 310 > cx ? cx - 300 : left
                    let top = py < 10 ? 0 : py
                    top = top + 530 > cy ? cy - 520 : top

                    phoneRoot.style.left = left + "px"
                    phoneRoot.style.top = top + "px"
                }
            }, true)
            // BroadcastChannel Events
            const self = this
            this.bc.onmessage = ({data: {event, params}}) => {
                return
                // console.log('tbc.onMessage', {event, params})
                const localStartCall = () => {
                    if (self.session) return
                    // console.log('tbcStartCall -> ... INIT')
                    const {callerId, isPartner} = params
                    self.state.isPartner = isPartner
                    self.state.callerId = callerId

                    self.state.inIncoming = true
                    self.state.isDialingPanel = true
                    self.startCall()
                }
                if (event === 'tbcStartCall') {
                    // console.log('tbcStartCall', params)
                    if (!self.session && !self.state.inIncoming) {
                        self.state.isDisplayLastState = self.state.isDisplay
                    }
                    localStartCall()
                    if (self.id === self.windows.at(-1) && !self.session) {
                        const ringParams = {id: self.sipSessions[0]}
                        self.bc.postMessage({event: "tbcRing", params: ringParams})
                    }
                } else if (event === 'tbcAnswerCall') {
                    // console.log('tbcAnswerCall', params)
                    if (self.session && params.id === self.id) {
                        self.session.accept()
                    }
                    localStartCall()
                    self.state.inIncoming = false
                    self.state.phone_status = self.status.accepted
                    if (self.session) {
                        setTimeout(() => {
                            localStartCall()
                            self.state.inIncoming = false
                            self.state.phone_status = self.status.accepted
                        }, 500)
                    }

                } else if (event === "tbcEndCall") {
                    // console.log("tbcEndCall")
                    if (self.session) {
                        self.session.disconnect()
                    }
                    self.state.phone_status = self.status.ended
                    self.endCall().then()
                } else if (event === 'tbcNewTab') {
                    // console.log('tbcNewTab', params)
                    self.windows.push(params.id)
                    if (self.session) {
                        const syncParams = self.getJsonCallData()
                        self.bc.postMessage({event: "tbcSync", params: syncParams})
                    }
                } else if (event === 'tbcCloseTab') {
                    // console.log('tbcCloseTab', params)
                    const index = self.windows.indexOf(params.id)
                    if (index > -1) {
                        self.windows.splice(index, 1)
                        if (self.id === self.windows.at(-1)) {
                            self.userAgent.connect()
                        }
                    }
                } else if (event === 'tbcDtmf') {
                    // console.log('tbcDtmf', params)
                    if (self.session) {
                        self.sendDTMF(params.key)
                    }
                } else if (event === 'tbcTransfer') {
                    // console.log('tbcTransfer', params)
                    if (self.session) {
                        self.session.refer(params.phoneNumber)
                    }
                } else if (event === 'tbcForward') {
                    // console.log('tbcForward', params)
                    this.state.isCallForwarded = true
                    if (self.session) {
                        this.session.sendDTMF(`${this.attended_transfer_sequence}${params.phoneNumber}#`)
                    }
                } else if (event === 'tbcMicrophoneMute') {
                    // console.log('tbcMicrophoneMute')
                    if (self.session) {
                        if (params.mute === true) {
                            self.session.mute()
                        } else {
                            self.session.unmute()
                        }
                    }
                    self.state.isMicrophoneMute = params.mute
                } else if (event === 'tbcSoundMute') {
                    // console.log('tbcSoundMute')
                    self.state.isSoundMute = params.mute
                    self.setIncomingVolume()
                } else if (event === 'tbcCancelForward') {
                    // console.log('tbcCancelForward')
                    self._cancelForward()
                } else if (event === 'tbcSync') {
                    // console.log('tbcSync', params)
                    if (self.state.inCall === false) {
                        self.state.callerId = params.callerId
                        self.state.isPartner = params.isPartner
                        self.state.inCall = true
                        self.state.phone_status = params.phoneStatus
                        self.startCall()
                    }
                } else if (event === 'tbcSipSession') {
                    // console.log('tbcSipSession', params)
                    const {action} = params
                    if (action === 'push') {
                        self.sipSessions.push(params.id)
                    } else if (action === 'clear') {
                        self.sipSessions = []
                    } else if (action === 'pop') {
                        const index = self.sipSessions.indexOf(params.id)
                        if (index > -1) {
                            self.sipSessions.splice(index, 1)
                        }
                        if (self.sipSessions.length === 0) {
                            self.state.phone_status = self.status.ended
                            self.endCall().then()
                        }
                    }
                } else if (event === 'tbcRing') {
                    // if (params.id === self.id) self.incomingPlayer.play().catch()
                }
            }
            this.bc.postMessage({event: "tbcNewTab", params: {id: this.id}})
        })
    }

    _busPhoneToggleDisplay() {
        this.state.isDisplayLastState = !this.state.isDisplay
        this.toggleDisplay()
    }

    async _busPhoneHangUp() {
        await this._onClickEndCall()
    }

    async _busPhoneMakeForward(phoneNumber) {
        if (this.session) {
            // TODO: fix forward
            // this.session.sendDTMF(`${this.attended_transfer_sequence}${phoneNumber}#`)
        }
        this.bc.postMessage({event: "tbcForward", params: {phoneNumber}})
        this.state.isDialingPanel = true
        // this.state.isCallForwarded = true
        this.state.isForward = false
        this.state.isContacts = false
    }

    async prepareCall(props) {
        // state.inCall is off during a REST request: a second click would place another call.
        if (!this.state.inCall && !this.isOriginating) {
            this.state.isContactList = false
            this.state.callPhoneNumber = props.phone
            try {
                await this.searchPartner(props.phone)
            } catch (error) {
                console.warn("Infobip contact lookup failed", error)
                if (!this.session) {
                    this.state.isPartner = false
                    this.state.callerId = {phoneNumber: props.phone}
                }
            }
            if (this.state.inCall || this.session || this.isOriginating) return
            try {
                await this.makeCall(props)
            } catch (error) {
                if (!this.session) {
                    // Keep a call that arrived while the request was pending.
                    this.state.phone_status = this.status.ended
                    await this.endCall()
                }
                const message = error?.data?.message || error?.message || String(error)
                this.notification.add(message, {title: "Infobip", type: "danger"})
            }
        }
    }

    async setCallStatus(status) {
        const currentCallStatus = this.callStatus[status] ? this.callStatus[status] : this.callStatus.Failed
        this.notify(currentCallStatus.toUpperCase(), {sticky: false})
    }

    async updateToken() {
        // The infobip-rtc client has no in-place token update: fetch a
        // fresh token and re-initialize the client.
        const now = (new Date()).getTime()
        if (now - this.lastTokenRefresh < 10000) {
            this._retryTokenRefresh()
            return
        }
        this.lastTokenRefresh = now
        let token_data
        try {
            token_data = await this.orm.call('connect.user', 'get_infobip_client_token')
        } catch (error) {
            token_data = {error}
        }
        if (token_data.token) {
            // Disconnecting the SDK terminates any active call. Defer
            // replacement even if a call arrived while fetching the token.
            if (this.session || this.state.inCall) {
                this.refreshAfterCall = true
                return
            }
            this.token = token_data.token
            this.tokenExpiration = token_data.expiration
            // Detach the old client first: its own disconnect is not a failure.
            const oldAgent = this.userAgent
            this.userAgent = null
            try {
                oldAgent?.disconnect()
            } catch (e) {
                console.warn(e)
            }
            this.initUserAgent()
        } else if (token_data.error) {
            console.warn('Infobip token refresh failed:', token_data.error)
            this._retryTokenRefresh()
        }
    }

    _retryTokenRefresh() {
        // Without a retry one failed request leaves the phone offline
        // until the page is reloaded.
        if (this.tokenRetryTimer) {
            return
        }
        this.tokenRetryTimer = setTimeout(() => {
            this.tokenRetryTimer = null
            this.updateToken()
        }, this.tokenRetryDelay)
        this.tokenRetryDelay = Math.min(this.tokenRetryDelay * 2, TOKEN_RETRY_MAX_DELAY)
    }

    _scheduleTokenRefresh() {
        // Infobip tokens hard-expire: refresh proactively at ~90% TTL.
        if (this.tokenRefreshTimer) {
            clearTimeout(this.tokenRefreshTimer)
            this.tokenRefreshTimer = null
        }
        if (!this.tokenExpiration) {
            return
        }
        const ttl = Date.parse(this.tokenExpiration) - Date.now()
        if (isNaN(ttl) || ttl <= 0) {
            return
        }
        this.tokenRefreshTimer = setTimeout(() => {
            this.lastTokenRefresh = 0
            this.updateToken().then()
        }, Math.floor(ttl * 0.9))
    }

    initUserAgent() {
        const self = this
        if (!self.state.isActive) {
            return
        }
        const api = window.InfobipRTC
        if (!api?.createInfobipRtc) {
            console.error('infobip-rtc SDK is not loaded')
            return
        }
        let agent
        try {
            // Throws when the browser has no WebRTC, e.g. on a plain HTTP page.
            agent = api.createInfobipRtc(self.token, {debug: false})
        } catch (error) {
            console.error('Infobip web phone is unavailable:', error)
            return
        }
        self.userAgent = agent

        agent.on('connected', () => {
            self.sipRegistered = true
            self.tokenRetryDelay = TOKEN_RETRY_DELAY
        })

        agent.on('disconnected', (event) => {
            if (self.userAgent !== agent) return
            console.log('Infobip RTC disconnected:', event)
            self.sipRegistered = false
            self.updateToken().then()
        })

        agent.on('reconnecting', () => {
            self.sipRegistered = false
        })

        agent.on('reconnected', () => {
            self.sipRegistered = true
        })

        const onIncoming = (event) => {
            const incomingCall = event.incomingCall
            if (self.session === null) {
                self._handleIncoming(incomingCall, event.customData).then()
            } else if (typeof incomingCall.decline === 'function') {
                incomingCall.decline()
            }
        }
        agent.on('incoming-application-call', onIncoming)
        agent.on('incoming-webrtc-call', onIncoming)

        agent.connect()
        self._scheduleTokenRefresh()
    }

    _playRingtone() {
        if (this.state.isSoundMute) {
            return
        }
        if (!this.ringtoneAudio) {
            this.ringtoneAudio = new Audio('/connect_infobip/static/src/sounds/incoming-call.mp3')
            this.ringtoneAudio.loop = true
        }
        this.ringtoneAudio.play().catch(() => {})
    }

    _stopRingtone() {
        if (this.ringtoneAudio) {
            this.ringtoneAudio.pause()
            this.ringtoneAudio.currentTime = 0
        }
    }

    async _handleIncoming(call, customData) {
        const self = this
        const session = new InfobipSession(call, customData)
        session.incoming = true

        {
            self.state.isContactList = false
            let phoneNumber = session.customParameters.get('From')
            phoneNumber = phoneNumber ? phoneNumber : session.parameters.From
            const callCallerName = session.customParameters.get('CallerName')
            const callPartnerId = session.customParameters.get('Partner')
            const autoAnswer = session.customParameters.get('autoAnswer')

            if (self.session === null) {
                self.session = session
                self.sipSessions.push(self.id)
                const params = {id: self.id, action: 'push'}
                self.bc.postMessage({event: 'tbcSipSession', params})
            } else {
                session.reject()
                return
            }

            // A caller can hang up while the partner lookup is pending.
            session.on("accept", async function (data) {
                // console.log('incoming -> accept: ', data)
                if (self.session !== session) return
                self._stopRingtone()
                self.createCallCounter()
                self.state.phone_status = self.status.accepted
                await self.setCallStatus("Answered")
            })
            session.on("disconnect", (event) => self._finishSession(session, event))
            session.on("cancel", (event) => self._finishSession(session, event))

            self.state.callPhoneNumber = phoneNumber

            if (callPartnerId && callPartnerId !== 'false') {
                self.state.isPartner = true
                self.state.callerId = {
                    partnerId: parseInt(callPartnerId),
                    partnerName: callCallerName,
                    partnerIconUrl: self.computePartnerIconUrl(callPartnerId),
                    partnerUrl: self.computePartnerUrl(callPartnerId),
                    phoneNumber,
                }
            } else {
                self.state.callerId = {phoneNumber}
                try {
                    await self.searchPartner(phoneNumber, session)
                } catch (error) {
                    console.warn("Infobip caller lookup failed", error)
                }
                if (self.session !== session || session.ended) return
            }

            self.state.isDisplayLastState = self.state.isDisplay
            if (!self.state.isDisplay) {
                self.toggleDisplay()
            }
            const params = self.getJsonCallData()
            self.bc.postMessage({event: "tbcStartCall", params})

            self.state.inIncoming = true
            self.state.isDialingPanel = true
            self.startCall()
            if (autoAnswer === 'yes') {
                // console.log('Auto Answer')
                session.accept()
                self.state.phone_status = self.status.accepted
                self.state.inIncoming = false
                self.startCall()
            } else {
                self._playRingtone()
            }
        }
    }

    setIncomingVolume() {
        // The ringtone is played by this component (the SDK has no
        // ringtone option); the mute preference applies immediately.
        if (this.state.isSoundMute) {
            this._stopRingtone()
        } else if (this.session && this.state.inIncoming) {
            this._playRingtone()
        }
    }

    getJsonCallData() {
        return {
            id: this.session ? this.id : this.sipSessions[0],
            isPartner: this.state.isPartner,
            phoneStatus: this.state.phone_status,
            callerId: JSON.parse(JSON.stringify(this.state.callerId)),
        }
    }

    async makeCall(props) {
        const self = this
        // The call log and the extension lookup need the bare number.
        const phoneNumber = dialNumber(props.phone).replace('+', '')
        self.startCall()

        const syncParams = self.getJsonCallData()
        self.bc.postMessage({event: "tbcSync", params: syncParams})

        const api = window.InfobipRTC
        if (self.viaRest || !self.callsConfigId || !api?.ApplicationCallOptions
                || typeof self.userAgent?.callApplication !== 'function') {
            // Fallback (ADR-036): originate through the REST API — the
            // agent's own phone rings first (auto-answered here) and Odoo
            // bridges the destination; the incoming leg drives the UI.
            self.state.inCall = false
            // prepareCall() reports a refused request to the user.
            self.isOriginating = true
            try {
                await self.orm.call('connect.settings', 'originate_call',
                    [props.phone], {auto_answer: true})
            } finally {
                self.isOriginating = false
            }
            if (!self.session) {
                // The agent leg has not reached this browser yet, or rings the
                // external phone. Give the keypad back instead of waiting.
                await self.endCall()
            }
            return
        }
        // Dial the Calls configuration application so the call arrives as
        // CALL_RECEIVED and Odoo keeps control of the routing
        // (extensions, caller ID) and the ledger — ADR-036.
        if (self.closingSession) {
            // The SDK refuses a new call until the previous one has ended.
            const attempt = self.dialAttempt = {}
            await Promise.race([
                self.closingSession.finished,
                new Promise((resolve) => setTimeout(resolve, HANGUP_TIMEOUT)),
            ])
            // The user can hang up or answer another call meanwhile.
            if (self.dialAttempt !== attempt || !self.state.inCall || self.session) return
            self.closingSession = null
        }
        const options = api.ApplicationCallOptions.builder()
            .setAudio(true)
            .setCustomData({dialed_number: phoneNumber})
            .build()
        const call = self.userAgent.callApplication(self.callsConfigId, options)
        const session = new InfobipSession(call)
        session.engaged = true
        self.session = session

        session.on("accept", async function () {
            // console.log('outgoing -> accepted: ', data)
            if (self.session !== session) return
            self.createCallCounter()
            self.state.phone_status = self.status.accepted
            await self.setCallStatus("Answered")
            const params = self.getJsonCallData()
            self.bc.postMessage({event: "tbcAnswerCall", params})
        })
        session.on("disconnect", (event) => self._finishSession(session, event))
        session.on("cancel", (event) => self._finishSession(session, event))
    }

    _releaseSession() {
        const session = this.session
        this.session = null
        if (session) this.closingSession = session
        return session
    }

    async _finishSession(session, event) {
        // The user may have ended this call already and started another one.
        if (this.session !== session) return
        this.session = null
        this._stopRingtone()
        this.state.phone_status = this.status.ended
        const reason = event?.errorCode
        if (session.engaged && reason && !QUIET_HANGUPS.includes(reason.name)) {
            this.notification.add(reason.description || reason.name || "The call failed.",
                {title: "Infobip", type: "warning"})
        }
        this.bc.postMessage({event: "tbcEndCall"})
        await this.endCall()
    }

    startCall() {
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
        this.state.isDisplay = this.state.isDisplayLastState
        this.state.isContactList = false
        this.state.isDialingPanel = false
        this.state.inIncoming = false
        this.state.isKeypad = this.lastActiveTab === this.tabs.phone
        this.state.isContacts = this.lastActiveTab === this.tabs.contacts
        this.state.isFavorites = this.lastActiveTab === this.tabs.favorites
        this.state.isCalls = this.lastActiveTab === this.tabs.calls
        this.state.isTransfer = false
        this.state.isForward = false
        this.state.isCallForwarded = false
        this.state.isMicrophoneMute = false
        this.state.isPartner = false
        this.state.isWhatsapp = false
        this.state.callerId = {}
        this.state.phoneNumber = ''
        this.state.xPhoneInfoDisplay = ''
        this.phoneInput.el.value = this.state.phoneNumber
        this.state.inCall = false
        this.bus.trigger('busTraySetState', {isDisplay: this.state.isDisplay, inCall: this.state.inCall})
        this.state.activeTab = this.lastActiveTab
        if (this.lastActiveTab === this.tabs.calls) {
            this.getCalls()
        }
        if (this.refreshAfterCall) {
            this.refreshAfterCall = false
            this.lastTokenRefresh = 0
            this.updateToken()
        }

        this.destroyCallCounter()
        this.sipSessions = []
        this.state.xTransferTo = ''
        this.state.xTransferInfo = ''
        this.state.xTransferPartner = false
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

    async searchPartner(phoneNumber, session = null) {
        const partner = await this.getPartner(phoneNumber)
        if (this.session !== session || session?.ended) return
        if (partner) {
            this.state.isPartner = true
            this.state.callerId = this.computePartnerData(partner, phoneNumber)
        } else {
            this.state.isPartner = false
            const pbxUser = await this.getUser(phoneNumber)
            if (this.session !== session || session?.ended) return
            if (pbxUser) {
                this.state.callerId = this.computeUserData(pbxUser, phoneNumber)
                // A colleague already has a contact to open.
                this.state.isPartner = Boolean(pbxUser.partner_id)
            } else {
                this.state.callerId = {phoneNumber}
            }
        }
        return partner
    }

    async getPartner(phoneNumber) {
        const partner = await this.orm.call("res.partner", 'api_get_partner', [phoneNumber])
        return partner.id ? partner : false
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

    async getUser(phoneNumber) {
        return await this.orm.call("connect.user", 'get_user_by_exten_number', [phoneNumber])
    }

    computeUserData(user, phoneNumber) {
        return {
            partnerId: user.partner_id || false,
            partnerName: user.name,
            partnerIconUrl: this.computeUserIconUrl(user.user[0]),
            phoneNumber: phoneNumber,
        }
    }

    computeUserIconUrl(userId) {
        return `/web/image?model=res.users&field=avatar_128&id=${userId}`
    }

    createCallCounter() {
        const self = this
        clearInterval(self.callDurationTimerInstance)
        self.callDuration = 0
        self.state.callDurationTime = '00:00:00'
        self.callDurationTimerInstance = setInterval(() => {
            self.callDuration += 1
            self.state.callDurationTime = new Date((self.callDuration) * 1000).toISOString().substring(11, 19)
        }, 1000)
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
        if (this.state.isActive) {
            this.state.isDisplay = !this.state.isDisplay
            if (this.state.inCall) {
                this.state.isKeypad = false
                this.state.isDialingPanel = true
                this.state.isContacts = false
                this.state.isFavorites = false
                this.state.isCalls = false
                this.state.activeTab = this.tabs.phone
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

    _onClickMakeCall(ev) {
        // Read the field itself: the debounced search may not have run yet.
        const phone = dialNumber(this.phoneInput.el.value)
        if (/^\+?[0-9*#]+$/.test(phone)) {
            this.state.phoneNumber = ''
            this.phoneInput.el.value = this.state.phoneNumber
            this.prepareCall({phone})
        } else {
            this.notification.add("Enter a number or choose a contact.", {title: "Connect", type: "info"})
        }
    }

    _onClickContactCall(phoneNumber) {
        this.prepareCall({phone: phoneNumber})
    }

    _onClickPhone(ev) {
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

    _onClickFavorites(ev) {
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
        this.state.activeTab = this.tabs.phone
        this.state.isContacts = false
        this.state.isFavorites = false
        this.state.isTransfer = false
        this.state.isForward = false
        this.state.isCalls = false
        this.state.isKeypad = false
        this.state.isDialingPanel = true
    }

    _onClickKeypad(ev) {
        this.state.activeTab = this.tabs.phone
        this.state.isContacts = false
        this.state.isFavorites = false
        this.state.isTransfer = false
        this.state.isForward = false
        this.state.isCalls = false
        this.state.isKeypad = true
        this.state.isDialingPanel = false
        setFocus(this.phoneInput.el)
    }

    _onClickTransfer(ev) {
        if (this.state.isTransfer) return
        this.state.isForward = false
        this.state.isKeypad = false
        this.state.isDialingPanel = false
        this.state.isContacts = true
        this.state.isTransfer = true
        this.bus.trigger('busContactSetState', {isTransfer: true, isContactMode: true})
    }

    _onClickForward(ev) {
        if (this.state.isForward) return
        this.state.isTransfer = false
        this.state.isKeypad = false
        this.state.isDialingPanel = false
        this.state.isForward = true
        this.state.isContacts = true
        this.bus.trigger('busContactSetState', {isForward: true, isContactMode: true})
    }

    async _onClickMicrophoneMute(ev) {
        const session = this.session
        if (!session) return
        const mute = !this.state.isMicrophoneMute
        try {
            await session.mute(mute)
        } catch (error) {
            // Never show a muted microphone that still transmits.
            console.warn('Infobip mute failed:', error)
            this.notification.add("The microphone state did not change. Try again.", {title: "Infobip", type: "danger"})
            return
        }
        if (this.session !== session) return
        this.state.isMicrophoneMute = mute
        this.bc.postMessage({event: "tbcMicrophoneMute", params: {mute}})
    }

    _onClickSoundMute(ev) {
        this.state.isSoundMute = !this.state.isSoundMute
        localStorage.setItem('connect_is_sound_mute', `${this.state.isSoundMute}`)
        this.bc.postMessage({event: "tbcSoundMute", params: {mute: this.state.isSoundMute}})
        this.setIncomingVolume()
    }


    async _onClickEndCall(ev) {
        // The systray button also hangs up a call that is still ringing here.
        if (this.state.inIncoming) return this._onClickRejectIncoming(ev)
        this._releaseSession()?.disconnect()
        this.bc.postMessage({event: "tbcEndCall"})
        this.state.phone_status = this.status.ended
        await this.endCall()
        if (this.lastActiveTab === this.tabs.phone) {
            setFocus(this.phoneInput.el)
        }
    }

    _onClickAcceptIncoming(ev) {
        if (!this.session) return
        this._stopRingtone()
        this.session.accept()
        const params = this.getJsonCallData()
        this.bc.postMessage({event: "tbcAnswerCall", params})
        this.state.phone_status = this.status.accepted
        this.state.inIncoming = false
        this.startCall()
    }

    async _onClickRejectIncoming(ev) {
        this._stopRingtone()
        this._releaseSession()?.reject()
        this.bc.postMessage({event: "tbcEndCall"})
        this.state.inIncoming = false
        await this.endCall()
        if (this.lastActiveTab === this.tabs.phone) {
            setFocus(this.phoneInput.el)
        }
    }

    _onClickClose(ev) {
        this.state.isDisplayLastState = !this.state.isDisplay
        this.toggleDisplay()
    }

    _onClickKeypadButton(ev) {
        if (this.state.inCall) {
            if (this.session) {
                this.sendDTMF(ev.target.textContent)
            } else {
                this.bc.postMessage({event: "tbcDtmf", params: {key: ev.target.textContent}})
            }
        } else {
            this.state.phoneNumber = this.phoneInput.el.value + ev.target.textContent
            this.phoneInput.el.value = this.state.phoneNumber
        }
        this.phoneInput.el.focus()
    }

    _onClickBackSpace(ev) {
        setFocus(this.phoneInput.el)
        this.state.phoneNumber = this.phoneInput.el.value.slice(0, -1)
        this.phoneInput.el.value = this.state.phoneNumber
        if (this.state.isContactList) {
            this.bus.trigger('busContactSearchQuery', {searchQuery: this.phoneInput.el.value})
        }
        if (this.state.phoneNumber === '') this.state.isContactList = false
    }

    sendDTMF(key) {
        const validDTMF = ['0', '1', '2', '3', '4', '5', '6', '7', '8', '9', '*', '#']
        if (this.session && validDTMF.includes(key)) {
            // dialTone(key)
            this.session.sendDigits(key).catch((error) => console.warn('Infobip DTMF failed:', error))
        }
    }

    _onKeyupPhoneNumber(ev) {
        // Not debounced: each digit typed during a call is a separate tone.
        if (this.state.inCall) {
            this.sendDTMF(ev.key)
        } else if (ev.key === "Enter") {
            this._onClickMakeCall()
        }
    }

    _searchPhoneNumber() {
        if (this.state.inCall) return
        this.state.phoneNumber = this.phoneInput.el.value
        this.state.isContactList = this.state.phoneNumber !== ''
        this.bus.trigger('busContactSetState', {isContact: true})
        this.bus.trigger('busContactSearchQuery', {searchQuery: this.state.phoneNumber})
    }

    _createPartner() {
        let phone = this.state.callerId.phoneNumber
        if (this.session?.incoming) {
            // The caller comes without the plus. The contact would get a national number.
            phone = phone.replace(/^(?=[1-9]\d{6,}$)/, '+')
        }
        const context = {
            default_phone: phone,
            call_id: this.call_id,
            default_name: `Partner ${phone}`
        }
        this.action.doAction({
            context,
            res_model: 'res.partner',
            target: 'new',
            type: 'ir.actions.act_window',
            views: [[false, 'form']],
        })
    }

    _cancelForward() {
        this.state.isCallForwarded = false
        if (this.session) {
            this.session.sendDTMF(this.disconnect_call_sequence)
        } else {
            this.bc.postMessage({event: "tbcCancelForward"})
        }
    }
}
