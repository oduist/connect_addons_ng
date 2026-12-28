/** @odoo-module **/
"use strict"
import {ConnectBrand} from "@connect/components/brand/brand"
const { Component } = owl;
const { useState } = owl.hooks;
const { useRef } = owl.hooks;
const { onMounted } = owl.hooks;
const { onWillUnmount } = owl.hooks;
import {useService} from "@web/core/utils/hooks"
import { loadAssets } from "@web/core/assets";
const loadJS = url => loadAssets({jsLibs: [url]});

const LIB_URL = '/connect_livekit/static/lib/livekit-client.umd.min.js'
const ACTIVE_STATUSES = ['dialing', 'in-call']
// The SIP leg joins the room before it dials. A room still empty after this
// delay has already lost its far end.
const EMPTY_ROOM_DELAY = 5000

export class LivekitPhone extends Component {
    static template = 'connect_livekit.phone'
    static components = {ConnectBrand}
    static props = {
        bus: Object,
        config: Object,
    }

    setup() {
        this.orm = useService("orm")
        this.action = useService("action")
        this.busService = useService("connect.bus")
        this.notification = useService("notification")
        this.audioRef = useRef("lkAudio")
        this.state = useState({
            display: false,
            // idle | dialing | ringing | in-call
            status: 'idle',
            number: '',
            peer: '',
            roomName: '',
            muted: false,
        })
        this.room = null
        this.connectedRoom = null
        this.dialAttempt = null
        this.ringtone = new Audio('/connect_livekit/static/src/sounds/incoming-call.mp3')
        this.ringtone.loop = true
        this.ringback = new Audio('/connect_livekit/static/src/sounds/outgoing-call.mp3')
        this.ringback.loop = true

        onMounted(() => {
            this.props.bus.addEventListener('busLivekitPhoneToggle', () => {
                this.state.display = !this.state.display
            })
            this.busService.subscribe('connect_livekit.call', (payload) => {
                this.onBusCall(payload || {})
            })
            this.busService.start()
            // Every tab of this user receives the same bus events.
            this.tabs = new BroadcastChannel('connect_livekit')
            this.tabs.onmessage = ({data}) => this.onCallTaken(data.roomName)
            this.onPageHide = () => this.endRoomOnUnload()
            window.addEventListener('pagehide', this.onPageHide)
        })
        onWillUnmount(() => {
            this.tabs?.close()
            window.removeEventListener('pagehide', this.onPageHide)
            this.stopSounds()
            if (this.room) {
                this.room.disconnect()
            }
        })
    }

    stopSounds() {
        this.ringtone.pause()
        this.ringtone.currentTime = 0
        this.ringback.pause()
        this.ringback.currentTime = 0
    }

    setTrayState() {
        // The tray can be mounted again during a call and reads this value.
        this.props.bus.inCall = this.state.status !== 'idle'
        this.props.bus.trigger('busLivekitTrayState', {
            inCall: this.props.bus.inCall,
        })
    }

    /** Another tab or browser answered the call. */
    onCallTaken(roomName) {
        if (this.state.status === 'ringing' && this.state.roomName === roomName) {
            this.reset()
        }
    }

    /** Let one tab, preferably the visible one, join a click-to-call room. */
    async claimRoom(roomName) {
        if (!navigator.locks) {
            return true
        }
        if (document.hidden) {
            await new Promise((resolve) => setTimeout(resolve, 500))
        }
        return new Promise((resolve) => {
            navigator.locks.request(
                `connect_livekit.${roomName}`, {ifAvailable: true}, async (lock) => {
                    resolve(Boolean(lock))
                    if (lock) {
                        // Outlive the delay of the slower tabs.
                        await new Promise((release) => setTimeout(release, 10000))
                    }
                }).catch(() => resolve(true))
        })
    }

    async joinCall(payload) {
        const previous = ACTIVE_STATUSES.includes(this.state.status) && this.state.roomName
        // A widget dial still waiting for its room is replaced by this call.
        this.dialAttempt = null
        this.state.display = true
        this.state.peer = payload.name || payload.number || ''
        this.stopSounds()
        this.ringback.play().catch(() => {})
        if (previous && previous !== payload.room_name) {
            // Let go of the room first. Its Disconnected event would
            // otherwise reset the new call.
            const room = this.room
            this.room = null
            room?.disconnect().catch(() => {})
            // Leaving the room alone would keep the earlier carrier leg open.
            this.endRoom(previous)
        }
        await this.joinRoom(payload.room_name, 'dialing')
    }

    async onBusCall(payload) {
        const action = payload.action
        if (action === 'join') {
            // Click-to-call: the SIP leg is dialing, join the room now.
            if (await this.claimRoom(payload.room_name)) {
                await this.joinCall(payload)
            } else if (ACTIVE_STATUSES.includes(this.state.status)
                    && this.state.roomName && this.state.roomName !== payload.room_name) {
                // The new call replaces this one, in whichever tab it opened.
                await this.hangup()
            }
        } else if (action === 'ring') {
            if (this.state.status !== 'idle') {
                return // busy: leave the caller to other ring targets
            }
            this.state.display = true
            this.state.status = 'ringing'
            this.state.roomName = payload.room_name
            this.state.peer = payload.partner_name || payload.number || ''
            this.ringtone.play().catch(() => {})
            this.setTrayState()
        } else if (action === 'answered') {
            // The user accepted the call in another browser.
            this.onCallTaken(payload.room_name)
        } else if (action === 'hangup') {
            if (payload.room_name === this.state.roomName) {
                if (this.state.status === 'ringing') {
                    this.reset()
                } else if (this.state.status === 'in-call') {
                    // The caller left while this tab was still connecting.
                    await this.hangup()
                }
            }
        }
    }

    async ensureLib() {
        if (!window.LivekitClient) {
            await loadJS(LIB_URL)
        }
        return window.LivekitClient
    }

    async joinRoom(roomName, status) {
        this.state.roomName = roomName
        this.state.status = status
        this.setTrayState()
        try {
            const lk = await this.ensureLib()
            if (this.state.roomName !== roomName) {
                return
            }
            const data = await this.orm.call(
                'connect.user', 'get_livekit_room_token', [roomName])
            if (this.state.roomName !== roomName) {
                return
            }
            const room = new lk.Room()
            const previous = this.room
            this.room = room
            this.listenToRoom(lk, room)
            if (previous) {
                await previous.disconnect()
            }
            if (this.room !== room) {
                return
            }
            await room.connect(data.ws_url, data.token)
            if (this.room !== room) {
                await room.disconnect()
                return
            }
            this.connectedRoom = room
            setTimeout(() => this.endIfEmpty(room), EMPTY_ROOM_DELAY)
            await room.localParticipant.setMicrophoneEnabled(true)
            this.state.muted = false
        } catch (e) {
            if (this.state.roomName === roomName) {
                this.notification.add(String(e.message || e), {
                    title: 'LiveKit Phone', type: 'warning'})
                await this.hangup()
            }
        }
    }

    listenToRoom(lk, room) {
        room
            .on(lk.RoomEvent.TrackSubscribed, (track, publication, participant) => {
                if (this.room === room && track.kind === 'audio') {
                    // The SIP leg publishes its track while still dialing.
                    const callStatus = participant.attributes?.['sip.callStatus']
                    if (!callStatus || callStatus === 'active') {
                        this.setAnswered()
                    }
                    const media = track.attach()
                    if (this.audioRef.el) {
                        this.audioRef.el.appendChild(media)
                    }
                }
            })
            .on(lk.RoomEvent.ParticipantAttributesChanged, (changed, participant) => {
                if (this.room === room
                        && participant.attributes?.['sip.callStatus'] === 'active') {
                    this.setAnswered()
                }
            })
            .on(lk.RoomEvent.TrackUnsubscribed, (track) => {
                track.detach().forEach((m) => m.remove())
            })
            .on(lk.RoomEvent.Disconnected, (reason) => {
                // A failed connect() also emits this event. joinRoom() reports it.
                if (this.room === room && this.connectedRoom === room) {
                    const roomName = this.state.roomName
                    this.room = null
                    this.reset()
                    // After a lost connection the far end is still in the room.
                    if (![lk.DisconnectReason.DUPLICATE_IDENTITY,
                          lk.DisconnectReason.ROOM_DELETED].includes(reason)) {
                        this.endRoom(roomName)
                    }
                }
            })
            .on(lk.RoomEvent.ParticipantDisconnected, () => {
                // A full reconnect also emits this event, just before the
                // room state changes. Check after the state is known.
                setTimeout(() => this.endIfEmpty(room), 0)
            })
            // The far end may have left during the reconnect.
            .on(lk.RoomEvent.Reconnected, () => this.endIfEmpty(room))
    }

    /** 1:1 call: terminate when the far end left. */
    endIfEmpty(room) {
        if (this.room === room && room.state === 'connected'
                && room.remoteParticipants.size === 0) {
            this.hangup()
        }
    }

    setAnswered() {
        if (this.state.status === 'dialing') {
            this.stopSounds()
            this.state.status = 'in-call'
            this.setTrayState()
        }
    }

    onNumberKeydown(ev) {
        if (ev.key === 'Enter') {
            this.dial()
        }
    }

    async dial() {
        const number = (this.state.number || '').trim()
        if (!number || this.state.status !== 'idle') {
            return
        }
        this.state.status = 'dialing'
        this.state.peer = number
        const attempt = Symbol()
        this.dialAttempt = attempt
        this.setTrayState()
        try {
            const result = await this.orm.call(
                'connect.settings', 'originate_call', [number], {livekit_web_phone: true})
            if (this.dialAttempt !== attempt) {
                // Cancel was pressed before the carrier returned a room.
                if (result?.room_name) {
                    await this.endRoom(result.room_name)
                }
                return
            }
            if (result?.action === 'join') {
                await this.joinCall(result)
            } else {
                this.reset()
                if (result?.type) {
                    await this.action.doAction(result)
                }
            }
        } catch (e) {
            if (this.dialAttempt === attempt) {
                this.reset()
            }
            throw e
        }
    }

    async accept() {
        this.stopSounds()
        this.tabs?.postMessage({roomName: this.state.roomName})
        await this.joinRoom(this.state.roomName, 'in-call')
    }

    async decline() {
        await this.hangup()
    }

    async hangup() {
        const roomName = this.state.roomName
        const room = this.room
        this.room = null
        this.reset()
        try {
            if (room) {
                await room.disconnect()
            }
        } finally {
            await this.endRoom(roomName)
        }
    }

    async endRoom(roomName) {
        if (roomName) {
            try {
                await this.orm.call(
                    'connect.user', 'livekit_hangup_room', [roomName])
            } catch (e) {
                console.warn('LiveKit hangup failed', e)
            }
        }
    }

    /** Closing the tab would leave the far end alone on an open call. */
    endRoomOnUnload() {
        if (ACTIVE_STATUSES.includes(this.state.status) && this.state.roomName) {
            fetch('/web/dataset/call_kw/connect.user/livekit_hangup_room', {
                method: 'POST',
                keepalive: true,
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({jsonrpc: '2.0', method: 'call', params: {
                    model: 'connect.user',
                    method: 'livekit_hangup_room',
                    args: [this.state.roomName],
                    kwargs: {},
                }}),
            }).catch(() => {})
        }
    }

    async toggleMute() {
        const room = this.room
        if (!room) {
            return
        }
        try {
            await room.localParticipant.setMicrophoneEnabled(
                !room.localParticipant.isMicrophoneEnabled)
        } catch (e) {
            this.notification.add(String(e.message || e), {
                title: 'LiveKit Phone', type: 'warning'})
        }
        if (this.room === room) {
            this.state.muted = !room.localParticipant.isMicrophoneEnabled
        }
    }

    reset() {
        this.dialAttempt = null
        this.stopSounds()
        this.state.status = 'idle'
        this.state.peer = ''
        this.state.roomName = ''
        this.state.muted = false
        if (this.audioRef.el) {
            this.audioRef.el.innerHTML = ''
        }
        this.setTrayState()
    }

    close() {
        this.state.display = false
    }
}
