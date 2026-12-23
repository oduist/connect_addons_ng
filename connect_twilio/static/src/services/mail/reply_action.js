/** @odoo-module **/

/** Odoo 18 passes the component, Odoo 19 passes the action parameters. */
export function replyAction({title, icon, sequence, channel, enabled}) {
    function record(context) {
        return context.message ?? context.props?.message
    }
    async function reply(context) {
        const {orm, action} = (context.owner ?? context).env.services
        const result = await orm.call("connect.message", "action_twilio_chatter_reply", [record(context).id])
        return action.doAction({...result, views: [[false, "form"]]})
    }

    return {
        condition: (context) => Boolean(enabled() && record(context)?.message_type === channel),
        icon,
        sequence,
        title,
        name: title,
        onClick: reply,
        onSelected: reply,
    }
}
