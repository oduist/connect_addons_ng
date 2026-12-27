/** Run locally with node --test connect_freeswitch/tests/phone_panel.test.mjs. */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

/** Load a component without Odoo and Owl 3. The lifecycle hooks are not executed. */
function load(file, name) {
    const source = readFileSync(new URL(`../static/src/js/${file}`, import.meta.url), "utf8")
        .replace(/^import .*$/gm, "").replace(/^export /gm, "");
    // Every prop type is accepted: t.string().optional() and the like.
    const t = new Proxy(() => t, { get: () => t });
    let current;
    const stubs = {
        t,
        Component: class { env = current.env; },
        KeepLast: class { add(promise) { return promise; } },
        _t: text => text,
        onMounted() {}, onWillStart() {}, onWillUnmount() {}, onWillUpdateProps() {},
        proxy: state => state,
        signal: { ref: () => () => null },
        useProps: () => current.props,
        // Like Odoo, a request of a destroyed component never settles.
        useService: () => ({ add() {}, call: () => new Promise(() => {}) }),
    };
    const component = new Function(...Object.keys(stubs), `${source}\nreturn ${name};`)(...Object.values(stubs));
    return (props, env) => {
        current = { props, env };
        const instance = new component();
        // Owl 3 runs setup() after the class fields are initialized.
        instance.setup();
        return instance;
    };
}

test("parking works again after a retrieval closed its panel", async () => {
    const mountPanel = load("parking_panel.js", "ParkingPanel");
    const calls = [];
    const orm = { call: async (model, method) => { calls.push(method); } };
    for (let count = 1; count <= 2; count++) {
        const panel = mountPanel({ callState: "idle" }, { services: { orm } });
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
    const vertoClient = { state: "registered", call: async number => dialed.push(number) };
    const phone = load("phone_systray.js", "PhoneDialpad")(
        { state: "registered", callState: "idle", vertoClient });
    phone.state.number = "+41 (21) 512.11-40";
    await phone.onCall();
    assert.deepEqual(dialed, ["+41215121140"]);
});
