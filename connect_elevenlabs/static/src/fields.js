/** @odoo-module **/

import AbstractField from "web.AbstractField";
import fieldRegistry from "web.field_registry";

// Odoo 15 renders audio markup as text and has no field for JSON values.
// Both widgets are for read-only values built on the server.
export const HtmlField = AbstractField.extend({
    className: "o_el_html",
    supportedFieldTypes: ["char", "html"],

    _render() {
        this.$el.html(this.value || "");
    },
});

export const JsonField = AbstractField.extend({
    className: "o_el_json",
    supportedFieldTypes: ["json"],

    _render() {
        this.$el.text(this.value ? JSON.stringify(this.value, null, 2) : "");
    },
});

fieldRegistry.add("connect_elevenlabs_html", HtmlField);
fieldRegistry.add("connect_elevenlabs_json", JsonField);
