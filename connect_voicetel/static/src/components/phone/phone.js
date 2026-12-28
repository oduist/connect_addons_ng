/** @odoo-module **/
"use strict"
import {_t} from "@web/core/l10n/translation"
import { loadAssets } from "@web/core/assets";
const loadJS = url => loadAssets({jsLibs: [url]});
import {useService} from "@web/core/utils/hooks"
import {sprintf} from "@web/core/utils/strings"
import {Calls} from "@connect/components/calls/calls"
import {Favorites} from "@connect_voicetel/components/favorites/favorites"
import {Contacts} from "@connect_voicetel/components/contacts/contacts"
import {browser, cleanDialled, dialTone, setFocus, shownNumber} from "@connect_voicetel/js/utils"
const { Component } = owl;
const { useState } = owl.hooks;
const { useRef } = owl.hooks;
const { onWillStart } = owl.hooks;
const { onMounted } = owl.hooks;
import {debounce as useDebounced} from "@web/core/utils/timing"
import {user} from "@connect/utils/client"

const uid = user.userId

export class Phone extends Component {
    static template = 'connect_voicetel.phone'
    static props = {
        bus: Object,
    }
    static components = {Calls, Favorites, Contacts}

    constructor() {
        super(...arguments)
        this.bus = this.props.bus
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
            favorites: 'favorites'
        }
        this.status = {
            incoming: 'incoming',
            outgoing: 'outgoing',
            connecting: 'connecting',
            accepted: 'accepted',
            ended: 'ended'
        }
        this.title = _t('Phone')
        this.state = useState({
            isActive: true,
            registered: false,
            isDisplay: false,
            isDisplayLastState: false,
            isMicrophoneMute: false,
            isSoundMute: localStorage.getItem('connect_voicetel_is_sound_mute') === 'true',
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
        this.phoneInput = useRef('phone-input')

        this.userInput = useRef('user-input')
        this.user = uid
        this.phone_configs = {
            phone_sip_protocol: '',
            phone_sip_proxy: '',
            sip_password: '',
            sip_user: '',
            phone_stun_server: '',
            phone_websocket: '',
            phone_realm: '',
            sip_auth_user: ''
        }
        this.lastActiveTab = this.tabs.phone
        this.session = null
        this.userAgent = null
        this.call_id = null
        this.call_popup_is_enabled = false
        this.call_popup_is_sticky = false
        this.phone_ring_volume = 70
        this.isMaskCallNumber = false
        // Empty by default: VoiceML has no DTMF transfer feature codes,
        // so transfer/forward fall back to a blind SIP REFER.
        this.attended_transfer_sequence = ''
        this.disconnect_call_sequence = ''
        this.trace_sip = false
        // Move Phone
        this.mousePosition = {}
        this.offset = [0, 0]
        this.isDown = false
        this.phoneRoot = useRef("phone-root")
        this.phoneHeader = useRef("phone-header")
        // BroadcastChannel
        this.bc = new BroadcastChannel("connect_voicetel.phone")
        this.contactSearch = 'all'
        this.id = Math.floor(Math.random() * 1000000);
        this.windows = [this.id]
        this.sipSessions = []
        this.supressBroadcastChannel = false
        this.answeredElsewhere = null
        this.browser = navigator.userAgent.includes("Firefox") ? browser.firefox : browser.chrome
    }

    setup() {
        super.setup()
        this.orm = useService('orm')
        this.action = useService('action')
        this.notification = useService("notification")
        this.searchContacts = useDebounced((searchQuery) => {
            if (this.state.inCall || this.state.phoneNumber !== searchQuery) return
            this.bus.trigger('busContactSetState', {isContact: true})
            this.bus.trigger('busContactSearchQuery', {searchQuery})
        }, 400)

        this.notify = (message, {title = 'Phone', sticky = null, type = 'info'}) => {
            if (sticky === null) {
                sticky = this.call_popup_is_sticky
            }
            if (this.call_popup_is_enabled) {
                this.notification.add(message, {title, sticky, type})
            }
        }
        // A refused action needs an answer even when call popups are off.
        this.warn = (message) => {
            this.notification.add(message, {title: 'Phone', type: 'warning'})
        }

        onWillStart(async () => {
            await loadJS('/connect_voicetel/static/src/lib/jssip.min.js')

            this.testPlayer = new Audio()
            this.testPlayer.src = "/connect_voicetel/static/src/sounds/mute.mp3"
            this.testPlayer.volume = 0.5

            // EVENTS
            this.bus.addEventListener('busPhoneMakeCall', ({detail}) => this.prepareCall(detail))

            this.bus.addEventListener('busPhoneMakeTransfer', ({detail}) => this._busPhoneMakeTransfer(detail))

            this.bus.addEventListener('busPhoneMakeForward', ({detail}) => this._busPhoneMakeForward(detail))

            this.bus.addEventListener('busPhoneToggleDisplay', ({detail}) => this._busPhoneToggleDisplay(detail))

            this.bus.addEventListener('busPhoneHangUp', ({detail}) => this._busPhoneHangUp(detail))

            this.bus.addEventListener('busBugReport', ({detail}) => this._busBugReport(detail))

            // Get USER configs
            const {user_config, phone_config} = await this.orm.call('res.users', 'get_voicetel_sip_user_config', [uid])
            this.call_popup_is_enabled = phone_config.call_popup_is_enabled
            this.call_popup_is_sticky = phone_config.call_popup_is_sticky
            // Media volume throws outside 0..1, which would stop the phone from mounting.
            this.phone_ring_volume = Math.min(100, Math.max(0, phone_config.phone_ring_volume || 0))
            this.isMaskCallNumber = phone_config.mask_call_number

            if (user_config) {
                delete user_config['id']
                Object.assign(this.phone_configs, user_config)
            }

            // Get WebRTC configs
            const phone_pbx_configs = await this.orm.call("connect.settings", "voicetel_get_phone_settings")
            // VoiceML has no DTMF transfer feature codes: absent values keep
            // the phone on SIP REFER (guarded below).
            this.attended_transfer_sequence = phone_pbx_configs['attended_transfer_sequence'] || ''
            this.disconnect_call_sequence = phone_pbx_configs['disconnect_call_sequence'] || ''
            this.trace_sip = phone_pbx_configs['trace_sip'] || false
            this.contactSearch = phone_pbx_configs['transfer_contact_search'] || 'all'
            Object.assign(this.phone_configs, phone_pbx_configs.user_agent)

            this.dialPlayer = document.createElement("audio")
            this.dialPlayer.volume = this.phone_ring_volume / 100
            this.dialPlayer.setAttribute("src", "/connect_voicetel/static/src/sounds/outgoing-call.mp3")

            this.autoAnswerPlayer = document.createElement("audio")
            this.autoAnswerPlayer.volume = this.phone_ring_volume / 100
            this.autoAnswerPlayer.setAttribute("src", "/connect_voicetel/static/src/sounds/beep.mp3")

            this.incomingPlayer = document.createElement("audio")
            this.incomingPlayer.setAttribute("src", "/connect_voicetel/static/src/sounds/incoming-call-2.mp3")
            this.incomingPlayer.loop = true
            this.setIncomingVolume()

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

            window.addEventListener("pagehide", () => this._leaveTab())
            window.addEventListener("pageshow", (event) => {
                if (event.persisted) this._rejoinTabs()
            })
        })

        onMounted(() => {
            for (const key in this.phone_configs) {
                if (!['sip_auth_user', 'phone_stun_server'].includes(key) && !this.phone_configs[key]) {
                    console.error(`Missing config: "${key}" for Phone!`)
                    this.state.isActive = false
                }
            }
            this.initUserAgent()

            const phoneRoot = this.phoneRoot.el
            this.phoneHeader.el.addEventListener("mousedown", function (e) {
                if (e.target.closest(".o_header_close")) return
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

                    const left = Math.max(0, Math.min(px, cx - phoneRoot.offsetWidth))
                    const top = Math.max(0, Math.min(py, cy - phoneRoot.offsetHeight))
                    phoneRoot.style.left = left + "px"
                    phoneRoot.style.top = top + "px"
                }
            }, true)
            // BroadcastChannel Events
            const self = this
            this.bc.onmessage = ({data: {event, params}}) => {
                // console.log('bc.onMessage', {event, params})
                const rememberOwner = () => {
                    // A tab opened during a call missed the original 'push'.
                    if (params.id && !self.sipSessions.includes(params.id)) self.sipSessions.push(params.id)
                }
                const localStartCall = () => {
                    if (self.session) return
                    // console.log('bcStartCall -> ... INIT')
                    const {callerId, isPartner} = params
                    self.state.isPartner = isPartner
                    self.state.callerId = callerId

                    self.state.inIncoming = true
                    self.state.isDialingPanel = true
                    self.startCall()
                }
                if (event === 'bcStartCall') {
                    // console.log('bcStartCall', params)
                    // A mirrored call has opened the phone already.
                    if (!self.session && !self.state.inIncoming && !self.state.inCall) {
                        self.state.isDisplayLastState = self.state.isDisplay
                    }
                    if (!self.session) rememberOwner()
                    localStartCall()
                    if (self.id === self.windows.at(-1) && !self.session) {
                        const ringParams = {id: params.id}
                        self.bc.postMessage({event: "bcRing", params: ringParams})
                    } else if (self.id === self.windows.at(-1)) {
                        self.bc.postMessage({event: "bcRinging"})
                    }
                } else if (event === 'bcAnswerCall') {
                    // console.log('bcAnswerCall', params)
                    self._stopRinging()
                    if (self.session && params.id === self.id) {
                        self._answer()
                    }
                    if (!self.session) {
                        // This tab's own call was cancelled before the answer arrived.
                        if (params.id !== self.id) self._mirrorAnsweredCall(params)
                    } else {
                        self.state.inIncoming = false
                        self.state.phone_status = self.status.accepted
                        // The platform cancels this tab's leg once the other answer goes through.
                        if (params.id !== self.id) self.answeredElsewhere = params
                    }

                } else if (event === "bcEndCall") {
                    // console.log("bcEndCall")
                    self.answeredElsewhere = null
                    if (self.session) {
                        self.supressBroadcastChannel = true
                        self._terminate(self.session)
                    }
                    self.state.phone_status = self.status.ended
                    self.endCall().then()
                } else if (event === 'bcNewTab') {
                    // console.log('bcNewTab', params)
                    self.windows.push(params.id)
                    // After another tab answered, that one describes the call.
                    if (self.session && !self.answeredElsewhere) {
                        const syncParams = self.getJsonCallData()
                        self.bc.postMessage({event: "bcSync", params: syncParams})
                    }
                } else if (event === 'bcCloseTab') {
                    // console.log('bcCloseTab', params)
                    const index = self.windows.indexOf(params.id)
                    if (index > -1) self.windows.splice(index, 1)
                    // A tab does not know the older ones, but their refresh may hold the registration.
                    if (self.id === self.windows.at(-1)) {
                        self.userAgent?.register()
                        // The closed tab was the one playing the ringtone.
                        if (self.session && self.state.inIncoming) self._play(self.incomingPlayer)
                    }
                } else if (event === 'bcDtmf') {
                    // console.log('bcDtmf', params)
                    if (self.session) {
                        self.sendDTMF(params.key)
                    }
                } else if (event === 'bcTransfer') {
                    // console.log('bcTransfer', params)
                    if (self.session) self._refer(params.phoneNumber)
                } else if (event === 'bcForwardFailed') {
                    if (self.state.inCall) self._warnForwardFailed()
                } else if (event === 'bcForward') {
                    // console.log('bcForward', params)
                    self.state.isCallForwarded = true
                    if (self.session) {
                        self.session.sendDTMF(`${self.attended_transfer_sequence}${params.phoneNumber}#`)
                    }
                } else if (event === 'bcMicrophoneMute') {
                    // console.log('bcMicrophoneMute')
                    if (self.session) {
                        if (params.mute === true) {
                            self.session.mute()
                        } else {
                            self.session.unmute()
                        }
                    }
                    self.state.isMicrophoneMute = params.mute
                } else if (event === 'bcSoundMute') {
                    // console.log('bcSoundMute')
                    self.state.isSoundMute = params.mute
                    self.setIncomingVolume()
                } else if (event === 'bcCancelForward') {
                    // console.log('bcCancelForward')
                    self.state.isCallForwarded = false
                    if (self.session && self.disconnect_call_sequence) {
                        self.session.sendDTMF(self.disconnect_call_sequence)
                    }
                } else if (event === 'bcSync') {
                    // console.log('bcSync', params)
                    if (self.state.inCall === false && !self.session) {
                        self.state.callerId = params.callerId
                        self.state.isPartner = params.isPartner
                        self.state.inCall = true
                        self.state.inIncoming = Boolean(params.inIncoming)
                        self.state.phone_status = params.phoneStatus
                        self.state.isMicrophoneMute = Boolean(params.isMicrophoneMute)
                        self.state.isCallForwarded = Boolean(params.isCallForwarded)
                        rememberOwner()
                        self.startCall()
                    }
                } else if (event === 'bcSipSession') {
                    // console.log('bcSipSession', params)
                    const {action} = params
                    if (action === 'push') {
                        self.sipSessions.push(params.id)
                    } else if (action === 'clear') {
                        self.sipSessions = []
                    } else if (action === 'pop') {
                        if (self.answeredElsewhere?.id === params.id) {
                            self.answeredElsewhere = null
                            // The other answer fell through while this leg still rings.
                            if (self.session?.isInProgress()) {
                                self.state.phone_status = self.status.ended
                                self.state.inIncoming = true
                                self.startCall()
                                if (self.id === self.windows.filter((id) => id !== params.id).at(-1)) {
                                    self._play(self.incomingPlayer)
                                }
                            }
                        }
                        const index = self.sipSessions.indexOf(params.id);
                        if (index > -1) {
                            self.sipSessions.splice(index, 1);
                        }
                        if (self.sipSessions.length === 0 && !self.session) {
                            self.state.phone_status = self.status.ended
                            self.endCall().then()
                        }
                    }
                } else if (event === 'bcRing') {
                    // A busy tab may reply after the call was answered or lost.
                    if (params.id === self.id && self.session && self.state.inIncoming) {
                        clearTimeout(self.ringFallback)
                        self._play(self.incomingPlayer)
                    }
                } else if (event === 'bcRinging') {
                    clearTimeout(self.ringFallback)
                }
            }
            this.bc.postMessage({event: "bcNewTab", params: {id: this.id}})
        })
    }

    _busPhoneToggleDisplay() {
        this.state.isDisplayLastState = !this.state.isDisplay
        this.toggleDisplay()
    }

    async _busPhoneMakeTransfer(phoneNumber) {
        if (this.session) {
            this._refer(phoneNumber)
        } else {
            this.bc.postMessage({event: "bcTransfer", params: {phoneNumber}})
        }
        // The call is still up until the other side takes it over.
        this._onClickDialingPanel()
    }

    /** Hand the call over with a blind SIP REFER and leave it once that worked. */
    _refer(phoneNumber) {
        const session = this.session
        const isCurrent = () => this.session === session && !session.isEnded()
        const failed = () => {
            if (!isCurrent()) return
            this._warnForwardFailed()
            // The user may have forwarded the call from another tab.
            this.bc.postMessage({event: "bcForwardFailed"})
        }
        try {
            const sent = session.refer(phoneNumber, {
                eventHandlers: {
                    requestFailed: failed,
                    failed,
                    accepted: () => { if (isCurrent()) session.terminate() },
                },
            })
            if (!sent) failed()
        } catch (e) {
            // JsSIP throws on a target it cannot parse.
            console.error(e)
            failed()
        }
    }

    _warnForwardFailed() {
        this.warn(_t('The call could not be forwarded!'))
    }

    async _busPhoneHangUp() {
        await this._onClickEndCall()
    }

    _busBugReport() {
        const state = JSON.stringify(this.state)
        console.log(`[PHONE]:\n {state: ${state}}\n\nthis:${this}`)
    }

    async _busPhoneMakeForward(phoneNumber) {
        // No attended-transfer feature code on VoiceML: blind transfer
        // through SIP REFER, as the VoiceML desktop phone does.
        if (!this.attended_transfer_sequence) return this._busPhoneMakeTransfer(phoneNumber)
        if (this.session) {
            this.session.sendDTMF(`${this.attended_transfer_sequence}${phoneNumber}#`)
        }
        this.bc.postMessage({event: "bcForward", params: {phoneNumber}})
        this.state.isDialingPanel = true
        this.state.isCallForwarded = true
        this.state.isForward = false
        this.state.isContacts = false
    }

    async prepareCall(props) {
        // The lookup below is asynchronous: a second click must not dial twice.
        if (this.state.inCall || this.session || this.isPreparingCall) return
        const phone = this.dialNumber(props.phone)
        if (!phone) {
            this.warn('The phone call has no number!')
            return
        }
        if (!this.state.registered) {
            this.warn('Not registered to the SIP server!')
            return
        }
        this.isPreparingCall = true
        try {
            this.state.isContactList = false
            this.state.callPhoneNumber = phone
            // An incoming call may take the line during the lookup.
            const isFree = () => !this.state.inCall && !this.session
            await this.searchPartner(phone, isFree)
            if (!isFree()) return
            this.makeCall({...props, phone})
        } finally {
            this.isPreparingCall = false
        }
    }

    /** Drop the formatting of a written number; leave SIP user names alone. */
    dialNumber(phone) {
        return cleanDialled(phone)
    }

    /** Browsers reject play() without a user gesture or when paused early. */
    _play(player) {
        player.play()?.catch((error) => console.error(`Failed to play local media: ${error.message}`))
    }

    _stopRinging() {
        clearTimeout(this.ringFallback)
        this.incomingPlayer.pause()
        this.incomingPlayer.currentTime = 0
    }

    _answer() {
        // Two tabs may answer the same call. JsSIP throws on the second answer.
        if (!this.session.isInProgress()) return
        this.session.answer({
            pcConfig: this.pcConfig,
            // By default JsSIP opens the camera for a video caller and refuses the call without one.
            mediaConstraints: {audio: true, video: false},
        })
    }

    /** End the call. A ringing one is refused as busy: JsSIP's own 480 reads as no answer. */
    _terminate(session) {
        if (session.direction === 'incoming' && session.isInProgress()) {
            session.terminate({status_code: 486, reason_phrase: 'Busy Here'})
        } else {
            session.terminate()
        }
    }

    /** Tell the other tabs, even when idle: the last open one takes the calls. */
    _leaveTab() {
        if (this.session) {
            this.bc.postMessage({event: 'bcSipSession', params: {id: this.id, action: 'pop'}})
        }
        this.bc.postMessage({event: "bcCloseTab", params: {id: this.id}})
        if (this.session) this.session.terminate()
    }

    _rejoinTabs() {
        this.windows = [this.id]
        this.bc.postMessage({event: "bcNewTab", params: {id: this.id}})
        this.userAgent?.register()
    }

    /** The phone field calls the desk phone while this phone is offline. */
    _setRegistered(registered) {
        this.state.registered = registered
        this.bus.phoneRegistered = registered
    }

    async setCallStatus(status) {
        const currentCallStatus = this.callStatus[status] ? this.callStatus[status] : this.callStatus.Failed
        this.notify(currentCallStatus.toUpperCase(), {title: 'Phone', sticky: false})
    }

    initUserAgent() {
        const self = this
        if (!self.state.isActive) {
            return
        }
        if (!navigator.mediaDevices?.getUserMedia) {
            this.state.isActive = false
            this.warn('Microphone access is unavailable. Open Odoo over HTTPS in a WebRTC browser.')
            return
        }

        const {
            sip_user,
            sip_auth_user,
            sip_password,
            phone_sip_proxy,
            phone_sip_protocol,
            phone_websocket,
            phone_stun_server,
            phone_realm,
        } = self.phone_configs

        try {
            self.socket = new JsSIP.WebSocketInterface(phone_websocket)
        } catch (e) {
            console.error(e)
            this.state.isActive = false
            return
        }
        self.socket.via_transport = phone_sip_protocol
        const stun = (phone_stun_server || '').trim()
        self.pcConfig = {iceServers: []}
        if (stun) {
            self.pcConfig.iceServers.push({urls: /^stuns?:/i.test(stun) ? stun : `stun:${stun}`})
        }
        self.configuration = {
            sockets: [self.socket],
            realm: phone_realm,
            display_name: sip_user,
            uri: `sip:${sip_user}@${phone_sip_proxy}`,
            password: sip_password,
            // The registrar uses the Contact transport to select WebRTC
            // media (ICE and DTLS) for calls delivered over this WSS socket.
            contact_uri: `sip:${sip_user}@${phone_sip_proxy};transport=ws`,
            register: true,
            ...(sip_auth_user ? { authorization_user: sip_auth_user } : {})
        }

        try {
            self.userAgent = new JsSIP.UA(self.configuration)
        } catch (e) {
            console.error('-> ERROR! Agent initialization: ', e)
            this.state.isActive = false
            return
        }

        if (this.trace_sip) {
            JsSIP.debug.enable('JsSIP:*')
        } else {
            JsSIP.debug.disable('JsSIP:*')
        }

        for (const event of ['unregistered', 'registrationFailed', 'disconnected']) {
            self.userAgent.on(event, () => self._setRegistered(false))
        }
        self.userAgent.on('registrationFailed', ({response}) => {
            // JsSIP gives up after a timeout or a server error until the socket reconnects.
            if (response && (response.status_code < 500 || response.status_code > 599)) return
            setTimeout(() => {
                if (self.userAgent.isConnected() && !self.userAgent.isRegistered()) self.userAgent.register()
            }, 30000)
        })
        self.userAgent.on('registered', function (e) {
            self._setRegistered(true)
            console.log('SIP Registered')
        })
        self.userAgent.start()

        // HANDLE RTCSession
        self.userAgent.on("newRTCSession", async function ({session}) {
            if (session.direction === "outgoing") {
                session.connection.addEventListener("track", (e) => {
                    const remoteAudio = document.createElement('audio')
                    remoteAudio.srcObject = e.streams[0]
                    self._play(remoteAudio)
                    self.session = session
                })
            }

            if (session.direction === "incoming") {
                const phoneNumber = session._request.from._uri._user

                // inCall alone means another tab holds the call. Taking this one
                // would replace its screen and later drop it over the channel.
                if (self.session === null && !self.state.inCall) {
                    self.session = session
                    self.answeredElsewhere = null
                    self.state.phone_status = self.status.ended
                    self.sipSessions.push(self.id)
                    const params = {id: self.id, action: 'push'}
                    self.bc.postMessage({event: 'bcSipSession', params})
                } else {
                    self._terminate(session)
                    self.getCalls()
                    return
                }
                // console.log('Windows-> ', self.id, self.windows)
                session.on("failed", async function (data) {
                    // console.log('incoming -> failed: ', data)
                    self._stopRinging()
                    self.state.phone_status = self.status.ended
                    await self.failProcessing(data.cause)
                    const index = self.sipSessions.indexOf(self.id);
                    if (index > -1) self.sipSessions.splice(index, 1);
                    const params = {id: self.id, action: 'pop'}
                    self.bc.postMessage({event: 'bcSipSession', params})
                    self.session = null
                    self.supressBroadcastChannel = false
                    await self.endCall()
                    if (self.answeredElsewhere) self._mirrorAnsweredCall(self.answeredElsewhere)
                    self.answeredElsewhere = null
                })

                session.on('peerconnection', function (data) {
                    data.peerconnection.addEventListener('addstream', function (e) {
                        const remoteAudio = document.createElement('audio')
                        remoteAudio.srcObject = e.stream
                        self._play(remoteAudio)
                    })
                })
                // incoming call here
                session.on("accepted", async function (data) {
                    // console.log('incoming -> accepted: ', data)
                    self._stopRinging()
                    // JsSIP skips a mute pressed before the microphone opened.
                    if (session.isMuted().audio) {
                        session.unmute()
                        session.mute()
                    }
                    self.createCallCounter(phoneNumber)
                    self.state.phone_status = self.status.accepted
                    await self.setCallStatus("Answered")
                })
                session.on("ended", async function (data) {
                    // console.log('incoming -> ended: ', data)
                    self.state.phone_status = self.status.ended
                    await self.setCallStatus(data.cause)
                    await self.endCall()
                    self.session = null
                    if (self.supressBroadcastChannel) {
                        self.supressBroadcastChannel = false
                    } else {
                        self.bc.postMessage({event: "bcEndCall"})
                    }
                })

                const xTransferInfo = session._request.headers['X-Transfer-Info']
                self.state.xTransferInfo = xTransferInfo ? xTransferInfo[0].raw : ''

                let xTransferTo = session._request.headers['X-Transfer-To']
                xTransferTo = xTransferTo ? xTransferTo[0].raw : ''
                self.state.xTransferTo = xTransferTo
                self.state.xTransferPartner = xTransferTo ? self.computePartnerData({}, xTransferTo) : false
                if (xTransferTo) {
                    self.getPartner(xTransferTo).then((partner) => {
                        if (partner && self.session === session) {
                            self.state.xTransferPartner = self.computePartnerData(partner, xTransferTo)
                        }
                    })
                }

                self.state.isContactList = false


                self.state.callPhoneNumber = phoneNumber
                self.state.isPartner = false
                self.state.callerId = {
                    phoneNumber, displayNumber: shownNumber(phoneNumber, self.isMaskCallNumber),
                }
                // A slow server must not keep the phone silent. A late name still replaces the number.
                await Promise.race([
                    self.searchPartner(phoneNumber, () => self.session === session),
                    new Promise((resolve) => setTimeout(resolve, 1500)),
                ])
                // The caller hung up or another tab answered during the lookups.
                const isWaiting = () => self.session === session && self.state.phone_status !== self.status.accepted
                if (!isWaiting()) return

                self.state.isDisplayLastState = self.state.isDisplay

                let answerMode = session._request.headers['Answer-Mode']
                answerMode = answerMode ? answerMode[0].raw : false
                // The platform may ring every tab. If two answer, it drops one leg and
                // that tab ends the call for all, so the last tab goes first.
                const headStart = self.id === self.windows.at(-1) ? 0 : 500
                if (answerMode === 'Auto') {
                    // console.log('Auto Answer', answerMode)
                    const autoAnswer = () => {
                        if (!isWaiting()) return
                        self._onClickAcceptIncoming()
                        self._play(self.autoAnswerPlayer)
                    }
                    if (headStart) setTimeout(autoAnswer, headStart)
                    else autoAnswer()
                    return
                } else {
                    if (self.id === self.windows.at(-1)) {
                        self._play(self.incomingPlayer)
                    } else {
                        // The last tab may be frozen or gone without a pagehide event.
                        self.ringFallback = setTimeout(() => {
                            if (self.session === session && self.state.inIncoming) self._play(self.incomingPlayer)
                        }, 1000)
                    }
                }
                try {
                    const callInfo = session._request.headers['Call-Info']
                    const autoAnswer = callInfo ? callInfo[0].raw : ''
                    // Header parameters are case-insensitive; the endpoint setting offers both.
                    const answerAfter = /answer-after\s*=\s*"?(\d+)/i.exec(autoAnswer)
                    if (answerAfter) {
                        setTimeout(() => {
                            // Answered, declined or cancelled before the delay ran out.
                            if (self.session !== session || !self.state.inIncoming) return
                            self._onClickAcceptIncoming()
                        }, Number(answerAfter[1]) * 1000 + headStart)
                    }
                } catch (e) {
                    console.log(e)
                }

                if (!self.state.isDisplay) {
                    self.toggleDisplay()
                }
                const params = self.getJsonCallData()
                self.bc.postMessage({event: "bcStartCall", params})

                self.state.inIncoming = true
                self.state.isDialingPanel = true
                self.startCall()
            }
        })
    }

    async failProcessing(cause = null) {
        let sound, microphone = false
        // Check sound permission
        this.testPlayer.play().then(async () => {
            sound = true
            microphone = await this.checkMicrophonePermissions()
            this.failNotify(sound, microphone, cause)
        }).catch(async (e) => {
            microphone = await this.checkMicrophonePermissions()
            this.failNotify(sound, microphone, cause)
        })
    }

    failNotify(sound, microphone, cause) {
        if (sound && microphone) {
            this.notify(cause, {title: 'Failed', sticky: false, type: 'danger'})
        } else {
            let message = `${cause}<br/>Check permission for:`
            message += sound ? '' : '<br/>&emsp; - Sound'
            message += microphone ? '' : '<br/>&emsp; - Microphone'
            this.notification.add(message, {title: 'Phone', sticky: true, type: 'danger', messageIsHtml: true})
        }
    }

    async checkMicrophonePermissions() {
        if (this.browser === browser.chrome) {
            const permissionStatus = await navigator.permissions.query({name: 'microphone'})
            if (permissionStatus.state === "granted") {
                return true
            }
            // Check microphone permission for Firefox
        } else if (this.browser === browser.firefox) {
            console.log(this.browser)
            try {
                const stream = await navigator.mediaDevices.getUserMedia({video: false, audio: true})
                stream.getTracks().forEach(function (track) {
                    track.stop()
                })
                return true
            } catch (e) {
                console.error(`you got an error: ${e}`)
            }
        }
        return false
    }

    setIncomingVolume() {
        this.incomingPlayer.volume = this.state.isSoundMute ? 0 : this.phone_ring_volume / 100
    }

    getJsonCallData() {
        return {
            id: this.session ? this.id : this.sipSessions[0],
            isPartner: this.state.isPartner,
            inIncoming: this.state.inIncoming,
            phoneStatus: this.state.phone_status,
            isMicrophoneMute: this.state.isMicrophoneMute,
            isCallForwarded: this.state.isCallForwarded,
            callerId: JSON.parse(JSON.stringify(this.state.callerId)),
        }
    }

    makeCall(props) {
        const self = this
        const phoneNumber = props.phone
        self.startCall()

        const syncParams = self.getJsonCallData()
        self.bc.postMessage({event: "bcSync", params: syncParams})
        self.eventHandlers = {
            'connecting': function (data) {
                // console.log('outgoing -> connecting: ', data)
                self._play(self.dialPlayer)
                self.dialPlayer.loop = true
                self.state.phone_status = self.status.connecting
            },
            'confirmed': function (data) {
                // console.log('outgoing -> confirmed: ', data)
            },
            'accepted': async function (data) {
                // console.log('outgoing -> accepted: ', data)
                self.dialPlayer.pause()
                self.dialPlayer.currentTime = 0
                self.createCallCounter(phoneNumber)
                self.state.phone_status = self.status.accepted
                await self.setCallStatus("Answered")
                const params = self.getJsonCallData()
                self.bc.postMessage({event: "bcAnswerCall", params})
            },
            'ended': async function (data) {
                // console.log('outgoing -> ended: ', data)
                self.dialPlayer.pause()
                self.dialPlayer.currentTime = 0
                self.state.phone_status = self.status.ended
                await self.setCallStatus(data.cause)
                await self.endCall()
                self.session = null
                if (self.supressBroadcastChannel) {
                    self.supressBroadcastChannel = false
                } else {
                    self.bc.postMessage({event: "bcEndCall"})
                }
            },
            'failed': async function (data) {
                // console.log('outgoing -> failed: ', data)
                self.dialPlayer.pause()
                self.dialPlayer.currentTime = 0
                self.state.phone_status = self.status.ended
                await self.failProcessing(data.cause)
                self.session = null
                await self.endCall()
                if (!self.supressBroadcastChannel) self.bc.postMessage({event: "bcEndCall"})
                self.supressBroadcastChannel = false
            }
        }

        const options = {
            'eventHandlers': self.eventHandlers,
            'pcConfig': self.pcConfig,
            'mediaConstraints': {'audio': true, 'video': false}
        }

        try {
            self.session = self.userAgent.call(`sip:${phoneNumber}`, options)
        } catch (e) {
            // JsSIP throws on a target it cannot parse, after the call screen opened.
            console.error(e)
            self.state.phone_status = self.status.ended
            self.endCall()
            self.bc.postMessage({event: "bcEndCall"})
            self.warn(sprintf(_t("Cannot call %s"), self.state.callerId.displayNumber))
        }
    }

    /** Show the call another tab holds, so this one declines a second call. */
    _mirrorAnsweredCall({id, callerId, isPartner}) {
        if (id && !this.sipSessions.includes(id)) this.sipSessions.push(id)
        this.state.callerId = callerId
        this.state.isPartner = isPartner
        this.state.inIncoming = false
        this.state.phone_status = this.status.accepted
        this.startCall()
    }

    startCall() {
        this.state.inCall = true
        this.state.isDialingPanel = true
        this.state.isContacts = false
        this.state.isContactList = false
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
        this.state.inCall = false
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
        this.state.phoneNumber = ''
        this.state.xPhoneInfoDisplay = ''
        this.phoneInput.el.value = this.state.phoneNumber
        this.bus.trigger('busTraySetState', {isDisplay: this.state.isDisplay, inCall: this.state.inCall})
        this.state.activeTab = this.lastActiveTab
        if (this.lastActiveTab === this.tabs.calls) {
            this.getCalls()
        }
        this.destroyCallCounter()
        this.sipSessions = []
        this.state.xTransferTo = ''
        this.state.xTransferInfo = ''
        this.state.xTransferPartner = false
        // The forward picker must not keep forwarding once the call is over.
        this.bus.trigger('busContactSetState', {isContact: true})
    }

    async getPartner(phoneNumber) {
        if (!phoneNumber) return false
        try {
            const partner = await this.orm.call("res.partner", 'api_get_partner', [phoneNumber])
            return partner && partner.id ? partner : false
        } catch (e) {
            // The caller's name is optional. The call has to ring without it.
            console.error(e)
            return false
        }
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

    /** Show who `phoneNumber` is, unless another call took the screen meanwhile. */
    async searchPartner(phoneNumber, isCurrent = () => true) {
        const partner = await this.getPartner(phoneNumber)
        const pbxUser = partner ? false : await this.getUser(phoneNumber)
        if (!isCurrent()) return partner
        // A colleague has a contact too.
        this.state.isPartner = Boolean(partner || pbxUser?.partner_id)
        if (partner) {
            this.state.callerId = this.computePartnerData(partner, phoneNumber)
        } else if (pbxUser) {
            this.state.callerId = this.computeUserData(pbxUser, phoneNumber)
        } else {
            const displayNumber = shownNumber(phoneNumber, this.isMaskCallNumber)
            this.state.callerId = {phoneNumber, displayNumber}
        }
        return partner
    }

    computePartnerData(partner, phoneNumber) {
        const displayNumber = shownNumber(phoneNumber, this.isMaskCallNumber)
        return {
            partnerId: partner.id,
            partnerName: partner.name,
            partnerIconUrl: this.computePartnerIconUrl(partner.id),
            partnerUrl: this.computePartnerUrl(partner.id),
            phoneNumber,
            displayNumber,
        }
    }

    computePartnerUrl(partnerId) {
        return `/web#id=${partnerId}&model=res.partner&view_type=form`
    }

    computePartnerIconUrl(partnerId) {
        return `/web/image?model=res.partner&field=avatar_128&id=${partnerId}`
    }

    async getUser(phoneNumber) {
        // An empty number would match every colleague without an extension.
        if (!phoneNumber) return false
        try {
            return await this.orm.call("connect.user", 'get_user_by_exten_number', [phoneNumber])
        } catch (e) {
            console.error(e)
            return false
        }
    }

    computeUserData(user, phoneNumber) {
        return {
            // get_user_by_exten_number returns the colleague's own contact.
            partnerId: user.partner_id || false,
            partnerName: user.name,
            partnerIconUrl: this.computeUserIconUrl(user.user[0]),
            phoneNumber: phoneNumber,
            displayNumber: phoneNumber
        }
    }

    computeUserIconUrl(userId) {
        return `/web/image?model=res.users&field=avatar_128&id=${userId}`
    }

    createCallCounter(phoneNumber) {
        const self = this
        self.callDuration = 0
        self.state.callDurationTime = '00:00:00'
        const startedAt = Date.now()
        self.callDurationTimerInstance = setInterval(() => {
            self.callDuration = Math.floor((Date.now() - startedAt) / 1000)
            if (self.state.callerId.phoneNumber === phoneNumber) {
                self.state.callDurationTime = new Date((self.callDuration) * 1000).toISOString().substring(11, 19)
            }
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
                this.state.isTransfer = false
                this.state.isForward = false
                this.state.isFavorites = false
                this.state.isCalls = false
                this.state.activeTab = this.tabs.phone
                this.bus.trigger('busTraySetState', {isDisplay: this.state.isDisplay, inCall: this.state.inCall})
            } else {
                setFocus(this.phoneInput.el)
            }
        } else {
            this.warn('Missing configs! Check "User / Preferences"!')
        }
    }

    getCalls() {
        this.bus.trigger('busCallsGetCalls')
    }

    _onClickMakeCall(ev) {
        if (this.state.phoneNumber) {
            if (!this.state.registered) {
                this.warn('Not registered to the SIP server!')
                return
            }
            const phone = this.state.phoneNumber
            this.state.phoneNumber = ''
            this.phoneInput.el.value = this.state.phoneNumber
            this.prepareCall({phone})
        } else {
            this.warn("The phone call has no number!")
        }
    }

    _onClickContactCall(phoneNumber) {
        this.prepareCall({phone: phoneNumber})
    }

    _onClickPhone(ev) {
        this.state.activeTab = this.tabs.phone
        this.setLastActiveTab()
        // Leaving the picker for another tab must not keep its button stuck.
        this.state.isTransfer = false
        this.state.isForward = false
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
        // Leaving the picker for another tab must not keep its button stuck.
        this.state.isTransfer = false
        this.state.isForward = false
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
        // Leaving the picker for another tab must not keep its button stuck.
        this.state.isTransfer = false
        this.state.isForward = false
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
        // Leaving the picker for another tab must not keep its button stuck.
        this.state.isTransfer = false
        this.state.isForward = false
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
        this.state.isTransfer = false
        this.state.isForward = false
        this.state.isFavorites = false
        this.state.isCalls = false
        this.state.isKeypad = false
        this.state.isDialingPanel = true
    }

    _onClickKeypad(ev) {
        this.state.activeTab = this.tabs.phone
        this.state.isContacts = false
        this.state.isTransfer = false
        this.state.isForward = false
        this.phoneInput.el.value = ""
        this.state.isFavorites = false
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
        this.state.isFavorites = false
        this.state.isCalls = false
        this.state.isContacts = true
        this.state.isTransfer = true
        this.bus.trigger('busContactSetState', {isTransfer: true})
    }

    _onClickForward(ev) {
        if (this.state.isForward) return
        this.state.isTransfer = false
        this.state.isKeypad = false
        this.state.isDialingPanel = false
        this.state.isFavorites = false
        this.state.isCalls = false
        this.state.isForward = true
        this.state.isContacts = true
        this.bus.trigger('busContactSetState', {isForward: true, isContactMode: true})
    }

    _onClickMicrophoneMute(ev) {
        if (this.session) {
            if (this.state.isMicrophoneMute) {
                this.session.unmute()
            } else {
                this.session.mute()
            }
        }
        this.state.isMicrophoneMute = !this.state.isMicrophoneMute
        this.bc.postMessage({event: "bcMicrophoneMute", params: {mute: this.state.isMicrophoneMute}})
    }

    _onClickSoundMute(ev) {
        this.state.isSoundMute = !this.state.isSoundMute
        localStorage.setItem('connect_voicetel_is_sound_mute', `${this.state.isSoundMute}`)
        this.bc.postMessage({event: "bcSoundMute", params: {mute: this.state.isSoundMute}})
        this.setIncomingVolume()
    }


    async _onClickEndCall(ev) {
        if (this.session) {
            this.supressBroadcastChannel = true
            this._terminate(this.session)
        }
        this.bc.postMessage({event: "bcEndCall"})
        this.state.phone_status = this.status.ended
        await this.endCall()
        if (this.lastActiveTab === this.tabs.phone) {
            setFocus(this.phoneInput.el)
        }
    }

    _onClickAcceptIncoming() {
        // The browser may still ask for the microphone before the call connects.
        this._stopRinging()
        if (this.session) {
            this._answer()
        }
        const params = this.getJsonCallData()
        this.bc.postMessage({event: "bcAnswerCall", params})
        this.state.phone_status = this.status.accepted
        this.state.inIncoming = false
        this.startCall()
    }

    async _onClickRejectIncoming(ev) {
        if (this.session) {
            this.supressBroadcastChannel = true
            this._terminate(this.session)
        }
        this.bc.postMessage({event: "bcEndCall"})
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
        const key = ev.currentTarget.textContent.trim()
        if (this.state.inCall) {
            this.phoneInput.el.value += key
            if (this.session) {
                this.sendDTMF(key)
            } else {
                this.bc.postMessage({event: "bcDtmf", params: {key}})
            }
        } else {
            this.state.phoneNumber += key
            this.phoneInput.el.value = this.state.phoneNumber
        }
        this.phoneInput.el.focus()
    }

    _onClickBackSpace(ev) {
        setFocus(this.phoneInput.el)
        this.state.phoneNumber = this.state.phoneNumber.slice(0, -1)
        this.phoneInput.el.value = this.state.phoneNumber
        if (this.state.isContactList) {
            this.searchContacts(this.state.phoneNumber)
        }
        if (this.state.phoneNumber === '') this.state.isContactList = false
    }

    sendDTMF(key) {
        const validDTMF = ['0', '1', '2', '3', '4', '5', '6', '7', '8', '9', '*', '#']
        if (validDTMF.includes(key)) {
            try {
                this.session.sendDTMF(key)
            } catch (e) {
                // JsSIP throws until the answer has gone out.
                console.error(e)
                return
            }
            dialTone(key)
        }
    }

    /** Pasted and dropped text arrives without a key event. */
    _onInputPhoneNumber(ev) {
        if (!this.state.inCall) {
            this.state.phoneNumber = this.phoneInput.el.value
            this.state.isContactList = this.state.phoneNumber !== ''
            this.searchContacts(this.state.phoneNumber)
            return
        }
        // On keyup, "#" reads as "3" once Shift is released. Send what was typed.
        for (const key of ev.data || '') {
            if (this.session) {
                this.sendDTMF(key)
            } else {
                this.bc.postMessage({event: "bcDtmf", params: {key}})
            }
        }
    }

    _onEnterPhoneNumber(ev) {
        if (this.state.inCall || ev.key !== "Enter") return
        this.state.phoneNumber = this.phoneInput.el.value
        // A name opens the search. Only something dialable is called.
        if (/^[+0-9*#()./\s-]+$/.test(this.state.phoneNumber.trim())) this._onClickMakeCall()
    }

    _createPartner() {
        const context = {
            default_phone: this.state.callerId.phoneNumber,
            call_id: this.call_id,
            default_name: `Partner ${this.state.callerId.phoneNumber}`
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
        if (this.session && this.disconnect_call_sequence) {
            this.session.sendDTMF(this.disconnect_call_sequence)
        }
        this.bc.postMessage({event: "bcCancelForward"})
    }
}
