/** @odoo-module **/

export function setFocus(el) {
    setTimeout(() => {
        el.focus()
    }, 100)
}

export function getNotifyMessage(isPartner, contact) {
    const partnerAvatar = isPartner ? `
            <div>
                <img alt="Avatar" style="max-height: 100px; max-width: 100px;" class="rounded-circle" src="${contact.partnerIconUrl}"/>
            </div>` : ''
    const partnerRef = isPartner ? `
            <p class="text-center"><strong>Partner:</strong>
                <a href='/web#id=${contact.partnerId}&model=res.partner&view_type=form'>
                    ${contact.partnerName}
                </a>
            </p>` : ''
    return `
            <div class="d-flex align-items-center justify-content-center">
                ${partnerAvatar}
                <div>
                    <p class="text-center">Incoming call at ${contact.phone_number}</p>
                </div>
                ${partnerRef}
            </div>
        `
}

// What can be dialled as a number, as opposed to a name search.
const DIALABLE = /^[+0-9*#()./\s\u2010-\u2015-]+$/
// Invisible direction marks that come along with numbers copied from other apps.
const DIRECTION_MARKS = /[\u200e\u200f\u202a-\u202e\u2066-\u2069]/g

/** A bare extension or E.164, or '' when the value holds no number to dial. */
export function dialNumber(value) {
    const text = String(value || '').replace(DIRECTION_MARKS, '').trim()
    if (!DIALABLE.test(text) || !/[0-9*#]/.test(text)) return ''
    const number = text.replace(/[^+0-9*#]/g, '').replace(/^00(?=[1-9]\d{6})/, '+')
    // Two numbers in one field, such as "+49 30 1234567 / +49 170 7654321".
    if (number.lastIndexOf('+') > 0 || number.replace(/\D/g, '').length > 15) return ''
    // A national number keeps its zero: Odoo adds the country of the company.
    return number.length > 8 && /^[1-9]\d*$/.test(number) ? `+${number}` : number
}

export function cleanNumber(number) {
    return number ? number.replace(/[^0-9+]/g, '') : ''
}

export function dialTone(key) {
    const keyFrequency = {
        1: [697.0, 1209.0],
        2: [697.0, 1336.0],
        3: [697.0, 1477.0],
        4: [770.0, 1209.0],
        5: [770.0, 1336.0],
        6: [770.0, 1477.0],
        7: [852.0, 1209.0],
        8: [852.0, 1336.0],
        9: [852.0, 1477.0],
        0: [941.0, 1336.0],
        "*": [941.0, 1209.0],
        "#": [941.0, 1477.0],
    }

    const [freq1, freq2] = keyFrequency[key]

    let contextClass = (window.AudioContext ||
        window.webkitAudioContext ||
        window.mozAudioContext ||
        window.oAudioContext ||
        window.msAudioContext)

    if (contextClass) {
        let context = new contextClass()

        let oscillator1 = context.createOscillator()
        oscillator1.frequency.value = freq1
        let gainNode = context.createGain ? context.createGain() : context.createGainNode();
        oscillator1.connect(gainNode, 0, 0)
        gainNode.connect(context.destination)
        gainNode.gain.value = .1
        oscillator1.start ? oscillator1.start(0) : oscillator1.noteOn(0)

        let oscillator2 = context.createOscillator()
        oscillator2.frequency.value = freq2
        gainNode = context.createGain ? context.createGain() : context.createGainNode()
        oscillator2.connect(gainNode)
        gainNode.connect(context.destination)

        gainNode.gain.value = .1
        oscillator2.start ? oscillator2.start(0) : oscillator2.noteOn(0)
        setTimeout(() => {
            oscillator1.disconnect()
            oscillator2.disconnect()
        }, 100)
    }
}

export const browser = {chrome: 'chrome', safari: 'safari', firefox: 'firefox'}