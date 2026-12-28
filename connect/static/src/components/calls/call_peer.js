/** @odoo-module **/

/** Describe a widget call from the side of the given user. */
export function callPeer(call, userId) {
    // Someone who dials a group they belong to is both caller and recipient.
    // They placed the call, and the payload names no other single colleague.
    const received = call.called_users[0] === userId && call.caller_user?.[0] !== userId
    const number = received ? call.caller : call.called
    const colleague = received ? call.caller_user : call.called_users
    const user = colleague?.length && colleague[0] !== userId ? colleague : false
    let name = user ? user[1] : ""
    let avatar = "/connect/static/src/images/default_contact.jpg"
    if (call.partner) {
        // The display name is "Company, Contact". Show only the contact.
        name = call.partner_name || call.partner[1]
        avatar = `/web/image?model=res.partner&field=avatar_128&id=${call.partner[0]}`
    } else if (user) {
        avatar = `/web/image?model=res.users&field=avatar_128&id=${user[0]}`
    }
    return {received, number, name, avatar, user}
}
