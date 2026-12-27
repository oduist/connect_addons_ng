/** @odoo-module **/

// A delayed or incomplete authorization cannot become an ordinary PSTN call.
export async function prepareWhatsappDial(orm, state) {
    const input = state.phoneNumber
    // Same separators and international prefix as an ordinary dial (dial_number.js).
    const digits = input.replace(/[().\s-]/g, "").replace(/^00(?=[1-9]\d{6})/, "+")
    const phone = digits.startsWith("+") ? digits : "+" + digits
    const params = await orm.call("connect.twilio.domain", "prepare_whatsapp_call", [phone])
    if (state.inCall || state.phoneNumber !== input || !params?.ConnectWaSender ||
        params.To !== "whatsapp:" + phone || params.Called !== params.To) {
        return null
    }
    return {phone, whatsappParams: params}
}
