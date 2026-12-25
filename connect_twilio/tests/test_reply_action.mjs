import test from "node:test"
import assert from "node:assert/strict"
import {replyAction} from "../static/src/services/mail/reply_action.js"

for (const version of [18, 19]) {
    for (const channel of ["sms", "WhatsApp", "RCS"]) {
        test(`Odoo ${version} ${channel} replies use the checked mail record and open a draft`, async () => {
            const message = {id: 52, message_type: channel}
            const calls = []
            const draft = {target: "new", context: {default_res_id: 14}}
            const owner = {env: {services: {
                orm: {async call(...args) { calls.push(args); return draft }},
                action: {doAction(entry) { calls.push(entry) }},
            }}}
            const context = version === 19 ? {message, owner} : {...owner, props: {message}}
            let available = true
            const action = replyAction({title: "Reply", channel, enabled: () => available})
            assert.equal(version === 19 ? action.name : action.title, "Reply")
            assert.equal(action.condition(context), true)
            await (version === 19 ? action.onSelected(context) : action.onClick(context))
            assert.deepEqual(calls, [
                ["connect.message", "action_twilio_chatter_reply", [52]],
                {...draft, views: [[false, "form"]]},
            ])
            available = false
            assert.equal(action.condition(context), false)
            available = true
            message.message_type = "comment"
            assert.equal(action.condition(context), false)
        })
    }
}
