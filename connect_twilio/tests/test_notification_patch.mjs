import test from "node:test"
import assert from "node:assert/strict"
import {readFileSync} from "node:fs"
import {runInNewContext} from "node:vm"

const source = readFileSync(
    new URL("../static/src/services/mail/notification_model_patch.js", import.meta.url), "utf8")
    .replace(/^import .*$/gm, "")

test("the notification patch only uses what Odoo 16 accepts for existing fields", () => {
    let patch
    runInNewContext(source, {
        registerPatch: (value) => { patch = value },
        // @mail/model/model_field marks a declaration like this.
        attr: (value) => ({...value, fieldType: "attribute"}),
    })
    assert.equal(patch.name, "Notification")
    for (const [name, field] of Object.entries(patch.fields)) {
        assert.deepEqual(Object.keys(field), ["compute"], name)
    }
    const env = {_t: (text) => text}
    const {iconClass, iconTitle} = patch.fields
    assert.equal(iconClass.compute.call({notification_type: "RCS"}), "fa fa-commenting-o")
    assert.equal(iconTitle.compute.call({notification_type: "WhatsApp", env}), "WhatsApp")
    assert.equal(iconClass.compute.call({notification_type: "email", _super: () => "core"}), "core")
})
