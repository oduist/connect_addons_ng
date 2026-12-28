import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const source = readFileSync(new URL("../static/src/fields.js", import.meta.url), "utf8")
    .replace(/^import .*$/gm, "").replace(/^export /gm, "");
const widgets = {};
new Function("AbstractField", "fieldRegistry", source)(
    { extend: definition => definition }, { add: (name, widget) => { widgets[name] = widget; } });

function render(name, value) {
    const shown = {};
    widgets[name]._render.call({ value, $el: { html: v => { shown.html = v; }, text: v => { shown.text = v; } } });
    return shown;
}

test("server-built markup is rendered and JSON values stay text", () => {
    assert.deepEqual(render("connect_elevenlabs_html", "<audio controls></audio>"), { html: "<audio controls></audio>" });
    assert.deepEqual(render("connect_elevenlabs_html", false), { html: "" });
    assert.deepEqual(render("connect_elevenlabs_json", { file: "<b>.txt" }), { text: '{\n  "file": "<b>.txt"\n}' });
    assert.deepEqual(render("connect_elevenlabs_json", false), { text: "" });
});
