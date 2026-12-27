/** @odoo-module **/

// A delayed or incomplete authorization cannot become an ordinary PSTN call.
export async function prepareWhatsappDial(orm, state) {
    const input = state.phoneNumber
    const digits = input.replace(/[()\s-]/g, "")
    const phone = digits.startsWith("+") ? digits : "+" + digits
    const params = await orm.call("connect.twilio.domain", "prepare_whatsapp_call", [phone])
    if (state.inCall || state.phoneNumber !== input || !params?.ConnectWaSender ||
        params.To !== "whatsapp:" + phone || params.Called !== params.To) {
        return null
    }
    return {phone, whatsappParams: params}
}
