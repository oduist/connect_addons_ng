/** Run locally with node --test connect_freeswitch/tests/phone_panel.test.mjs. */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

/** Load a component without Odoo. The setup hooks are not executed. */
function load(file, name) {
    const source = readFileSync(new URL(`../static/src/js/${file}`, import.meta.url), "utf8")
        .replace(/^(import|const \{.*\} = owl).*$/gm, "").replace(/^export /gm, "");
    const stubs = {
        Component: class { constructor(props, env) { this.props = props; this.env = env; this.setup(); } },
        KeepLast: class { add(promise) { return promise; } },
        _t: text => text,
        onMounted() {}, onWillStart() {}, onWillUnmount() {}, onWillUpdateProps() {},
        useRef: () => ({ el: null }),
        useState: state => state,
        // Like Odoo, a request of a destroyed component never settles.
        useService: () => ({ add() {}, call: () => new Promise(() => {}) }),
    };
    return new Function(...Object.keys(stubs), `${source}\nreturn ${name};`)(...Object.values(stubs));
}

test("parking works again after a retrieval closed its panel", async () => {
    const ParkingPanel = load("parking_panel.js", "ParkingPanel");
    const calls = [];
    const orm = { call: async (model, method) => { calls.push(method); } };
    for (let count = 1; count <= 2; count++) {
        const panel = new ParkingPanel({ callState: "idle" }, { services: { orm } });
        const settled = await Promise.race([
            panel.onSlotClick({ id: 1, is_occupied: true }).then(() => true),
            new Promise(resolve => setImmediate(() => resolve(false))),
        ]);
        assert.equal(settled, true);
        assert.equal(calls.length, count);
    }
});

test("a pasted number with dots is dialed like click-to-call", async () => {
    const dialed = [];
    const PhoneDialpad = load("phone_systray.js", "PhoneDialpad");
    const vertoClient = { state: "registered", call: async number => dialed.push(number) };
    const phone = new PhoneDialpad({ state: "registered", callState: "idle", vertoClient });
    phone.state.number = "+41 (21) 512.11-40";
    await phone.onCall();
    assert.deepEqual(dialed, ["+41215121140"]);
});
