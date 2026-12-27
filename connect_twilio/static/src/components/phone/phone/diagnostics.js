/** @odoo-module **/

// SDK errors may include a SIP identity, destination, URLs or the original
// error with credentials. Only return a numeric code and local guidance.
const hints = {
    20101: 'Invalid Access Token — check Twilio API Key/Secret and Account SID in Connect settings.',
    20104: 'Access Token expired — the token TTL elapsed; it should auto-refresh.',
    31005: 'Connection error (transport/WebSocket to Twilio failed) — check network/firewall/proxy and that wss to Twilio is allowed.',
    31009: 'Transport error — no transport available to send the message.',
    31201: 'Authorization failed — check Twilio API Key/Secret and Account SID in Connect settings.',
    31202: 'Access Token signature rejected — check Twilio API Key/Secret in Connect settings.',
    31401: 'Microphone permission denied — allow microphone access for this site in the browser.',
    31402: 'Media acquisition failed — the browser could not get the microphone (permissions, no device, or it is used by another app). This is the #1 reason an outgoing call ends instantly.',
    31003: 'ICE connection failed — media path could not be established (NAT/firewall blocking UDP/media).',
    31000: 'General/unknown Twilio Voice error.',
    31204: 'Access Token: invalid signature.',
    31205: 'Access Token expired.',
}

export function voiceDiagnostic(error) {
    const code = error && error.code
    if (!Number.isInteger(code) || code < 10000 || code > 99999) {
        return {reason: "No Twilio error code available."}
    }
    return {code, reason: hints[code] || "Look up this code in the Twilio error dictionary."}
}
