/** @odoo-module **/

/**
 * Verto WebRTC Client for FreeSWITCH
 * Implements JSON-RPC over WebSocket for Verto signaling
 * Features: reconnection, session recovery (verto.attach), heartbeat
 */
export class VertoClient {
    constructor(options) {
        this.socketUrl = options.socketUrl;
        this.debug = options.debug;
        this.login = options.login;
        this.domain = (options.domain || '').trim();
        this.password = options.password;
        this.callerName = options.callerName || options.login;
        this.callerNumber = options.callerNumber || options.login;
        
        this.ws = null;
        this.sessionId = this._loadOrCreateSessionId();
        this.rpcId = 1;
        this.pendingRequests = new Map();
        this.currentCall = null;
        this.recoveringCallId = '';
        this.localStream = null;
        this.peerConnection = null;
        this.remoteAudio = null;
        
        this.onStateChange = options.onStateChange || (() => {});
        this.onCallStateChange = options.onCallStateChange || (() => {});
        this.onError = options.onError || (() => {});
        // Returns { login, password } or nothing.
        this.refreshCredentials = options.refreshCredentials || (async () => null);
        
        this.state = 'disconnected';
        this.callState = 'idle';
        
        // Reconnection settings
        this.intentionalDisconnect = false;
        this.reconnectAttempt = 0;
        this.reconnectTimer = null;
        this.baseReconnectDelay = 1000;
        this.maxReconnectDelay = 30000;
        this.loginRetryTimer = null;
        
        // Heartbeat settings
        this.heartbeatTimer = null;
        this.heartbeatInterval = 25000;
        this.lastPong = Date.now();
        this.echoPending = false;
        
        // Every open tab receives a click-to-call leg. Hidden tabs wait so
        // that the tab in use answers it.
        this.hiddenAnswerDelay = 1500;

        // ICE settings
        this.iceGatheringTimeout = 2000;

        // RTCPeerConnection rejects the whole list when a TURN server has no
        // credentials, and the settings cannot carry any.
        const iceServers = (options.iceServers || []).filter(
            ({ urls, username, credential }) => (username && credential) || !/^turns?:/i.test(urls));
        if (iceServers.length !== (options.iceServers || []).length) {
            console.warn('[Verto] Ignoring TURN servers without credentials');
        }
        this.iceServers = iceServers.length
            ? iceServers
            : [{ urls: 'stun:stun.l.google.com:19302' }];
    }

    /**
     * Update the Verto credentials in place (server-pushed via the bus when the
     * WebRTC password is rotated for this user — see ADR-141). The current
     * registration/call is left untouched; the next reconnect/re-login uses the
     * fresh password, so other tabs of the same user stay valid after another
     * tab rotated the password. A socket whose login was rejected with the old
     * password logs in again at once.
     */
    updateCredentials({ login, password }) {
        if (login) {
            this.login = login;
        }
        if (password) {
            this.password = password;
        }
        if (this.state === 'error' && this._isSocketOpen()) {
            this._clearLoginRetryTimer();
            this._setState('connecting');
            // _login() reports the failure.
            this._startSession().catch(() => {});
        }
    }

    _clearLoginRetryTimer() {
        clearTimeout(this.loginRetryTimer);
        this.loginRetryTimer = null;
    }

    _scheduleLoginRetry() {
        // FreeSWITCH keeps the socket open after a rejected login, so nothing
        // else would repeat it. The password may have been rotated while this
        // browser was offline, or Odoo was not serving the directory yet.
        this._clearLoginRetryTimer();
        this.loginRetryTimer = setTimeout(async () => {
            const waiting = () => this.state === 'error' && this._isSocketOpen();
            if (!waiting()) return;
            let credentials = null;
            try {
                credentials = await this.refreshCredentials();
            } catch (error) {
                console.warn('[Verto] Could not refresh credentials:', error);
            }
            // The refreshed password can also arrive over the bus first.
            if (waiting()) this.updateCredentials(credentials || {});
        }, this.maxReconnectDelay);
    }

    _isSocketOpen() {
        return this.ws?.readyState === WebSocket.OPEN;
    }

    getCallId() {
        return this.currentCall?.callId || '';
    }

    _loadOrCreateSessionId() {
        // FreeSWITCH allows one socket per session ID and drops the previous
        // one, so every tab needs its own. Keep the ID in storage only across
        // a reload; a duplicated tab must not inherit a copy.
        const storageKey = 'verto_session_id';
        let sessionId = null;
        try {
            sessionId = sessionStorage.getItem(storageKey);
            sessionStorage.removeItem(storageKey);
        } catch (e) {}
        sessionId = sessionId || this._generateUUID();
        globalThis.addEventListener?.('pagehide', () => {
            try {
                sessionStorage.setItem(storageKey, sessionId);
            } catch (e) {}
        });
        return sessionId;
    }

    _generateUUID() {
        return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (c) => {
            const r = Math.random() * 16 | 0;
            const v = c === 'x' ? r : (r & 0x3 | 0x8);
            return v.toString(16);
        });
    }

    _setState(state) {
        this.state = state;
        this.onStateChange(state);
    }

    _setCallState(state, data) {
        if (state === 'active' && this.currentCall && !this.currentCall.answeredAt) {
            this.currentCall.answeredAt = Date.now();
        }
        this.callState = state;
        this.onCallStateChange(state, data || {
            callerName: this.currentCall?.callerName,
            callerNumber: this.currentCall?.callerNumber,
        });
    }

    _appendDomain(value) {
        if (!value || !this.domain || value.includes('@')) {
            return value;
        }
        return `${value}@${this.domain}`;
    }

    async connect() {
        if (this.ws && this.ws.readyState === WebSocket.OPEN) {
            return;
        }

        this.intentionalDisconnect = false;
        this._setState('connecting');
        
        return new Promise((resolve, reject) => {
            try {
                this.ws = new WebSocket(this.socketUrl);
                
                this.ws.onopen = async () => {
                    console.log('[Verto] WebSocket connected');
                    this.reconnectAttempt = 0;
                    this._clearReconnectTimer();
                    
                    try {
                        await this._startSession();
                        resolve();
                    } catch (error) {
                        reject(error);
                    }
                };
                
                this.ws.onmessage = (event) => {
                    try {
                        this._handleMessage(JSON.parse(event.data));
                    } catch {
                        console.error('[Verto] Failed to process WebSocket message');
                    }
                };
                
                this.ws.onerror = (error) => {
                    console.error('[Verto] WebSocket error:', error);
                };
                
                this.ws.onclose = (event) => {
                    console.log('[Verto] WebSocket closed:', event.code);
                    this._stopHeartbeat();
                    this._rejectPendingRequests('Connection closed');
                    // No effect once the login has settled the promise.
                    reject(new Error('Connection closed'));
                    
                    if (this.intentionalDisconnect) {
                        this._setState('disconnected');
                        this._cleanupCall();
                    } else {
                        this._setState('disconnected');
                        // FreeSWITCH ends unanswered calls with the socket.
                        if (this.callState === 'incoming') this._cleanupCall();
                        this._scheduleReconnect();
                    }
                };
            } catch (error) {
                this._setState('error');
                reject(error);
            }
        });
    }

    disconnect() {
        this.intentionalDisconnect = true;
        this._clearReconnectTimer();
        this._clearLoginRetryTimer();
        this._stopHeartbeat();
        
        if (this.currentCall) {
            this.hangup();
        }
        if (this.ws) {
            this.ws.close();
            this.ws = null;
        }
        this._cleanupCall();
        this._setState('disconnected');
    }
    
    _scheduleReconnect() {
        if (this.intentionalDisconnect) return;

        // Keep trying at the maximum delay: a phone that gives up would miss
        // every call until the page is reloaded.
        const delay = Math.min(
            this.baseReconnectDelay * Math.pow(2, this.reconnectAttempt) + Math.random() * 1000,
            this.maxReconnectDelay
        );
        
        console.log(`[Verto] Reconnecting in ${Math.round(delay)}ms (attempt ${this.reconnectAttempt + 1})`);
        this._setState('reconnecting');
        
        this.reconnectTimer = setTimeout(async () => {
            this.reconnectAttempt++;
            try {
                await this.connect();
            } catch (error) {
                console.error('[Verto] Reconnect failed:', error);
            }
        }, delay);
    }
    
    _clearReconnectTimer() {
        if (this.reconnectTimer) {
            clearTimeout(this.reconnectTimer);
            this.reconnectTimer = null;
        }
    }
    
    _startHeartbeat() {
        this._stopHeartbeat();
        this.lastPong = Date.now();
        this.echoPending = false;
        
        // Elapsed time alone does not prove a dead socket: browsers run the
        // timers of a hidden tab only once a minute.
        this.heartbeatTimer = setInterval(() => {
            if (this.echoPending && Date.now() - this.lastPong > this.heartbeatInterval * 2) {
                console.log('[Verto] Heartbeat timeout, reconnecting...');
                this.ws?.close();
                return;
            }
            
            // Only a received frame proves liveness. A local RPC timeout
            // must not postpone reconnecting a dead socket.
            this.echoPending = true;
            this._sendRpc('echo', {}).catch(() => {});
        }, this.heartbeatInterval);
    }
    
    _stopHeartbeat() {
        if (this.heartbeatTimer) {
            clearInterval(this.heartbeatTimer);
            this.heartbeatTimer = null;
        }
    }
    
    _rejectPendingRequests(reason) {
        for (const [id, { reject }] of this.pendingRequests) {
            reject(new Error(reason));
        }
        this.pendingRequests.clear();
    }
    
    async _startSession() {
        // After login FreeSWITCH offers each surviving call through
        // verto.attach, then lists them in verto.clientReady.
        const call = this.currentCall;
        this.recoveringCallId = call && !call.preparing ? call.callId : '';
        await this._login();
        this._startHeartbeat();
    }

    _handleClientReady(params) {
        const callId = this.recoveringCallId;
        this.recoveringCallId = '';
        if (callId && callId === this.getCallId()
                && !(params.reattached_sessions || []).includes(callId)) {
            console.log('[Verto] Call ended while disconnected');
            this._cleanupCall();
        }
    }

    _cleanupCall() {
        if (this.localStream) {
            this.localStream.getTracks().forEach(track => track.stop());
            this.localStream = null;
        }
        if (this.peerConnection) {
            this.peerConnection.close();
            this.peerConnection = null;
        }
        if (this.remoteAudio) {
            this.remoteAudio.pause();
            this.remoteAudio.srcObject = null;
        }
        this.currentCall = null;
        this._setCallState('idle');
    }

    _sendRpc(method, params = {}) {
        const id = this.rpcId++;
        const message = {
            jsonrpc: '2.0',
            id: id,
            method: method,
            params: params
        };
        
        if (this.debug) {
            console.debug('[Verto] Sending:', method);
        }
        
        return new Promise((resolve, reject) => {
            if (!this._isSocketOpen()) {
                reject(new Error('Not connected'));
                return;
            }
            this.ws.send(JSON.stringify(message));
            this.pendingRequests.set(id, { resolve, reject });
            setTimeout(() => {
                if (this.pendingRequests.has(id)) {
                    this.pendingRequests.delete(id);
                    const error = new Error('Request timeout');
                    error.timeout = true;
                    reject(error);
                }
            }, 30000);
        });
    }

    async _login() {
        // Defensive guard: the server-side get_webrtc_config returns the
        // login as <login-local-part><res.users.id> (e.g. "litnimax42"),
        // never the raw email-style res.users.login. mod_verto splits the
        // JSON-RPC `login` parameter on '@' to derive (user, realm), so any
        // '@' in `this.login` would break authentication. If we ever see
        // one, log a warning to make the regression obvious.
        // See specs/decisions/016-verto-login-uses-user-id.md.
        if (typeof this.login === 'string' && this.login.includes('@')) {
            console.warn(
                '[Verto] login contains "@". ' +
                'This will likely fail because mod_verto splits on "@" to ' +
                'derive the SIP realm. Expected <login-local><id> from ' +
                'get_webrtc_config.'
            );
        }
        const password = this.password;
        try {
            const result = await this._sendRpc('login', {
                login: this._appendDomain(this.login),
                passwd: password,
                sessid: this.sessionId
            });
            
            console.log('[Verto] Login successful');
            this._clearLoginRetryTimer();
            this._setState('registered');
            return result;
        } catch (error) {
            // A closed socket is already being reconnected.
            if (!this._isSocketOpen()) throw error;
            // No answer means a dead socket, and the heartbeat that would
            // detect it starts only after a login. Closing it reconnects.
            if (error.timeout) {
                this.ws.close();
                throw error;
            }
            // Another tab rotated the password while this login was pending.
            if (this.password !== password) return this._login();
            console.error('[Verto] Login failed:', error);
            this._setState('error');
            this._scheduleLoginRetry();
            this.onError('Login failed');
            throw error;
        }
    }

    _handleMessage(msg) {
        if (this.debug) {
            console.debug(msg.method ? '[Verto] Received event' : '[Verto] Received response');
        }
        
        this.lastPong = Date.now();
        this.echoPending = false;
        if (!msg.method && this.pendingRequests.has(msg.id)) {
            const { resolve, reject } = this.pendingRequests.get(msg.id);
            this.pendingRequests.delete(msg.id);
            
            if (msg.error) {
                // Server error details can contain data from the request.
                const error = new Error('Verto RPC failed');
                if (Number.isInteger(msg.error.code)) {
                    error.code = msg.error.code;
                }
                reject(error);
            } else {
                resolve(msg.result);
            }
            return;
        }
        
        if (msg.method) {
            this._handleEvent(msg);
        }
    }

    _handleEvent(msg) {
        const method = msg.method;
        const params = msg.params || {};
        
        const callId = params.callID || params.dialogParams?.callID || params.eventData?.callID;
        const dialogEvent = ['verto.answer', 'verto.media', 'verto.bye', 'verto.display', 'verto.event'].includes(method);
        const stale = dialogEvent && (!this.currentCall || (callId && callId !== this.getCallId()));
        // Acknowledge late events without applying them to a newer dialog.
        switch (stale ? null : method) {
            case 'verto.answer':
                this._handleAnswer(params);
                break;
            case 'verto.media':
                this._handleMedia(params);
                break;
            case 'verto.bye':
                this._handleBye(params);
                break;
            case 'verto.display':
                this._handleDisplay(params);
                break;
            case 'verto.invite':
                this._handleInvite(params);
                break;
            case 'verto.attach':
                this._handleAttach(params);
                break;
            case 'verto.clientReady':
                this._handleClientReady(params);
                break;
            case 'verto.punt':
                this._handlePunt();
                break;
            case 'verto.event':
                this._handleVertoEvent(params);
                break;
            default:
                if (this.debug) {
                    console.debug('[Verto] Unhandled event');
                }
        }
        
        if (msg.id != null) {
            this.ws.send(JSON.stringify({
                jsonrpc: '2.0',
                id: msg.id,
                result: { method: method }
            }));
        }
    }
    
    _handleDisplay(params) {
        const dp = params.dialogParams || {};
        const name = params.display_name || dp.display_name || '';
        const number = params.display_number || dp.display_number || '';

        if (this.currentCall) {
            if (name) this.currentCall.callerName = name;
            if (number) this.currentCall.callerNumber = number;
            this._setCallState(this.callState, {
                callerName: this.currentCall.callerName,
                callerNumber: this.currentCall.callerNumber
            });
        }
    }
    
    async _handleAttach(params) {
        const callId = params.callID || (params.dialogParams || {}).callID;

        // Only recover our active call. End a call left over from a page
        // reload or a hangup made offline, or the other party hears silence.
        if (!this.currentCall || this.currentCall.callId !== callId) {
            console.log('[Verto] Ending unknown reattached call');
            await this._sendRpc('verto.bye', {
                sessid: this.sessionId,
                dialogParams: { callID: callId },
            }).catch(() => {});
            return;
        }

        if (!params.sdp) return;

        const call = this.currentCall;
        // A connection lost again offers the call anew while the previous
        // recovery may still be opening the microphone.
        const recovery = call.recovery = {};
        this.localStream?.getTracks().forEach(track => track.stop());
        this.peerConnection?.close();
        this.peerConnection = null;
        try {
            await this._answerOffer(call, params.sdp, 'verto.attach');
        } catch (error) {
            // The connection dropped again. The next login offers the call anew.
            if (!this._isSocketOpen() || call.recovery !== recovery) return;
            if (this.currentCall === call) {
                this.onError('Call recovery failed');
                await this.hangup();
            }
        }
    }

    _handlePunt() {
        console.log('[Verto] Server punt received');
        this.intentionalDisconnect = true;
        this._cleanupCall();
        this._setState('error');
        this.onError('Session terminated by server');
        this.ws?.close();
    }
    
    _handleVertoEvent(params) {
        if (params.eventData?.dialogState) {
            this._handleDialogState(params.eventData.dialogState);
        }
    }
    
    _handleDialogState(state) {
        switch (state) {
            case 'trying':
            case 'early':
                this._setCallState('ringing');
                break;
            case 'active':
                this._setCallState('active');
                break;
            case 'hangup':
            case 'destroy':
                this._cleanupCall();
                break;
        }
    }

    async _handleAnswer(params) {
        const call = this.currentCall;
        const pc = this.peerConnection;
        if (!call || !pc) return;
        try {
            // Verto can omit the final SDP after sending early media.
            await call.earlyMedia;
            if (this.currentCall !== call || this.peerConnection !== pc) return;
            if (pc.signalingState !== 'stable') {
                const sdp = params.sdp || pc.remoteDescription?.sdp;
                if (!sdp) throw new Error('Missing answer SDP');
                await pc.setRemoteDescription({ type: 'answer', sdp });
            }
            if (this.currentCall === call) this._setCallState('active');
        } catch (error) {
            if (this.currentCall === call) {
                this.onError('Could not establish call media');
                await this.hangup();
            }
        }
    }

    _handleMedia(params) {
        const call = this.currentCall;
        const pc = this.peerConnection;
        if (params.sdp && call && pc && pc.signalingState !== 'stable') {
            const { sdp } = params;
            call.earlyMedia = pc.setRemoteDescription({ type: 'pranswer', sdp })
                .catch(error => {
                    // Firefox has no provisional answers. FreeSWITCH does not
                    // send another SDP after early media, so this one is final.
                    if (error?.name !== 'NotSupportedError') throw error;
                    return pc.setRemoteDescription({ type: 'answer', sdp });
                })
                .catch(error => console.warn('[Verto] Early media unavailable:', error));
        }
    }

    _handleBye(params) {
        const callId = params.callID || params.dialogParams?.callID;
        if (callId && callId !== this.getCallId()) return;
        this._cleanupCall();
    }

    async _handleInvite(params) {
        const dp = params.dialogParams || {};
        const callId = params.callID || dp.callID;
        if (!callId || callId === this.getCallId()) return;
        if (this.currentCall) {
            // One media session per softphone. Decline only the new dialog.
            await this._sendRpc('verto.bye', {
                sessid: this.sessionId,
                dialogParams: { callID: callId },
                cause: 'USER_BUSY', causeCode: 17,
            }).catch(() => {});
            return;
        }

        const callerName = params.caller_id_name || dp.caller_id_name || '';
        const callerNumber = params.caller_id_number || dp.caller_id_number || '';

        this.currentCall = {
            callId,
            callerName,
            callerNumber,
            sdp: params.sdp,
            incoming: true
        };

        // Auto-answer if the channel variable is set (click-to-call originate)
        // mod_verto passes verto_h_* vars flat in params with prefix preserved
        const autoAnswer = params.verto_h_auto_answer;
        if (autoAnswer === 'true' || autoAnswer === true) {
            console.log('[Verto] Auto-answering call (click-to-call)');
            const call = this.currentCall;
            if (globalThis.document?.hidden) {
                await new Promise(resolve => setTimeout(resolve, this.hiddenAnswerDelay));
                if (this.currentCall !== call) return;
            }
            try {
                await this.answer();
                return;
            } catch (error) {
                // answer() already cleared the failed dialog.
                return;
            }
        }

        this._setCallState('incoming', { callerName, callerNumber });
    }

    async _getMediaStream() {
        if (!navigator.mediaDevices?.getUserMedia) {
            throw new Error('WebRTC not supported in this browser');
        }
        
        try {
            return await navigator.mediaDevices.getUserMedia({
                audio: true,
                video: false
            });
        } catch (error) {
            let message = 'Microphone access failed';
            if (error.name === 'NotAllowedError') {
                message = 'Microphone permission denied';
            } else if (error.name === 'NotFoundError') {
                message = 'No microphone found';
            } else if (error.name === 'NotReadableError') {
                message = 'Microphone in use by another application';
            }
            throw new Error(message);
        }
    }
    
    _createPeerConnection() {
        const pc = new RTCPeerConnection({
            iceServers: this.iceServers
        });
        
        pc.ontrack = (event) => {
            if (!this.remoteAudio) {
                this.remoteAudio = new Audio();
            }
            this.remoteAudio.srcObject = event.streams[0];
            this.remoteAudio.play().catch(err => {
                console.warn('[Verto] Audio autoplay blocked:', err);
                this.onError('Audio autoplay blocked. Click to enable audio.');
            });
        };
        
        pc.oniceconnectionstatechange = () => {
            console.log('[Verto] ICE connection state:', pc.iceConnectionState);
            if (pc.iceConnectionState === 'failed') {
                this.onError('Connection quality issues detected');
            }
        };
        
        return pc;
    }
    
    async _waitForIceGathering(pc) {
        if (pc.iceGatheringState === 'complete') return;
        // Verto sends a single SDP without trickle ICE. Wait for reflexive
        // and relay candidates even when the host candidate arrives first.
        return new Promise(resolve => {
            const done = () => {
                clearTimeout(timer);
                pc.onicegatheringstatechange = null;
                resolve();
            };
            const timer = setTimeout(done, this.iceGatheringTimeout);
            pc.onicegatheringstatechange = () => {
                if (pc.iceGatheringState === 'complete') done();
            };
        });
    }

    async _prepareMedia(call) {
        const { recovery } = call;
        const stream = await this._getMediaStream();
        if (this.currentCall !== call || call.recovery !== recovery) {
            stream.getTracks().forEach(track => track.stop());
            return null;
        }
        // Recovery replaces the stream. The user may have muted the old one
        // while the browser was opening the microphone again.
        const muted = this.isMuted();
        this.localStream = stream;
        const pc = this._createPeerConnection();
        this.peerConnection = pc;
        for (const track of stream.getTracks()) {
            track.enabled = !muted;
            pc.addTrack(track, stream);
        }
        return pc;
    }

    async call(destination) {
        if (this.state !== 'registered') {
            throw new Error('Not registered');
        }
        
        // An auto-answered call stays idle until its media is ready.
        if (this.currentCall || this.callState !== 'idle') {
            throw new Error('Call already in progress');
        }
        
        const callId = this._generateUUID();
        const call = { callId, destination, preparing: true };
        this.currentCall = call;
        this._setCallState('calling');
        try {
            const pc = await this._prepareMedia(call);
            if (!pc) return;
            const offer = await pc.createOffer({ offerToReceiveAudio: true, offerToReceiveVideo: false });
            await pc.setLocalDescription(offer);
            await this._waitForIceGathering(pc);
            if (this.currentCall !== call) return;
            call.preparing = false;
            await this._sendRpc('verto.invite', {
                sessid: this.sessionId,
                sdp: pc.localDescription.sdp,
                dialogParams: {
                    callID: callId,
                    destination_number: destination,
                    caller_id_name: this.callerName,
                    caller_id_number: this.callerNumber,
                    remote_caller_id_name: destination,
                    remote_caller_id_number: destination,
                    useVideo: false,
                    useStereo: false
                }
            });
            
            if (this.currentCall === call && this.callState === 'calling') {
                this._setCallState('ringing');
            }
        } catch (error) {
            if (this.currentCall !== call) return;
            console.error('[Verto] Call failed:', error);
            this._cleanupCall();
            this.onError('Call failed: ' + error.message);
            throw error;
        }
    }

    async _answerOffer(call, sdp, method = 'verto.answer') {
        const pc = await this._prepareMedia(call);
        if (!pc) return;
        await pc.setRemoteDescription({ type: 'offer', sdp });
        await pc.setLocalDescription(await pc.createAnswer());
        await this._waitForIceGathering(pc);
        if (this.currentCall !== call || this.peerConnection !== pc) return;
        await this._sendRpc(method, {
            sessid: this.sessionId,
            sdp: pc.localDescription.sdp,
            dialogParams: {
                callID: call.callId,
                caller_id_name: this.callerName,
                caller_id_number: this.callerNumber,
            },
        });
        if (this.currentCall === call) this._setCallState('active');
    }

    async answer() {
        const call = this.currentCall;
        if (!call?.incoming) throw new Error('No incoming call');
        if (call.answering) return;
        call.answering = true;
        // Stops the ringtone while the media is being prepared.
        if (this.callState === 'incoming') this._setCallState('incoming');
        try {
            await this._answerOffer(call, call.sdp);
        } catch (error) {
            if (this.currentCall !== call) return;
            this.hangup();
            this.onError('Answer failed: ' + error.message);
            throw error;
        }
    }

    async hangup() {
        const call = this.currentCall;
        if (!call) return;
        const declining = this.callState === 'incoming';
        // Cancel pending media acquisition immediately. No BYE is needed
        // when an outgoing invite has not yet been sent.
        this._cleanupCall();
        if (call.preparing) return;
        try {
            await this._sendRpc('verto.bye', {
                sessid: this.sessionId,
                dialogParams: { callID: call.callId },
                ...(declining ? { cause: 'CALL_REJECTED', causeCode: 21 } : {}),
            });
        } catch (error) {
            console.error('[Verto] Hangup error:', error);
        }
    }

    sendDTMF(digit) {
        if (!this.currentCall || this.callState !== 'active') {
            return;
        }
        
        this._sendRpc('verto.info', {
            sessid: this.sessionId,
            dtmf: digit,
            dialogParams: {
                callID: this.currentCall.callId
            }
        }).catch(error => console.warn('[Verto] DTMF failed:', error));
    }

    isMuted() {
        return this.localStream?.getAudioTracks()[0]?.enabled === false;
    }

    toggleMute() {
        if (this.localStream) {
            const audioTrack = this.localStream.getAudioTracks()[0];
            if (audioTrack) {
                audioTrack.enabled = !audioTrack.enabled;
                return !audioTrack.enabled;
            }
        }
        return false;
    }
}
