import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const source = await readFile(new URL("../static/src/widget/call_widget.js", import.meta.url), "utf8");
// Replace the Odoo imports. Only plain widget methods are exercised here.
const { CallWidget } = await import("data:text/javascript;base64," + Buffer.from(`
    class Component {}
    const schema = { optional: () => schema };
    const t = { boolean: () => schema };
    const useProps = () => ({});
    const registry = { category: () => ({ add() {} }) };
    ${source.replace(/import \{[\s\S]*?\} from "[^"]+";/g, "")}
`).toString("base64"));

function widget(phase) {
    const item = new CallWidget();
    item.props = {};
    item.state = { open: true, phase, keypad: true, digits: "" };
    return item;
}

test("Escape hides the keypad before closing the widget during a call", () => {
    const item = widget("active");
    item.onKeydown({ key: "Escape" });
    assert.deepEqual([item.state.keypad, item.state.open], [false, true]);
    item.onKeydown({ key: "Escape" });
    assert.equal(item.state.open, false);
});

test("one Escape closes the widget after a call ended with the keypad open", () => {
    const item = widget("ended");
    item.onKeydown({ key: "Escape" });
    assert.equal(item.state.open, false);
});
