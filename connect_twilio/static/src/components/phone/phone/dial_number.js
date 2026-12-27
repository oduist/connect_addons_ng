/** @odoo-module **/

// What can be dialled as a number, as opposed to a name search.
export const DIALABLE = /^[+0-9*#().\s-]+$/

/**
 * The form the call router understands: a bare extension, or E.164. Contacts
 * may only have a formatted number to offer.
 */
export function dialNumber(value) {
    let number = value
    if (DIALABLE.test(number)) {
        number = number.replace(/[().\s-]/g, '').replace(/^00(?=[1-9]\d{6})/, '+')
    }
    return number.length > 8 && number[0] !== '+' ? `+${number}` : number
}
