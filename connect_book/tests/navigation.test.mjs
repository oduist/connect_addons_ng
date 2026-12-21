import test from "node:test";
import assert from "node:assert/strict";
import {combineGuides, outline} from "../static/src/book/navigation.js";

const telnyx = {id: "connect_telnyx", title: "Telnyx", pages: [{id: "user"}]};
const setup = {...telnyx, pages: [{id: "setup"}]};
const core = {id: "connect", title: "Core", pages: [{id: "install"}]};

test("join authorized guides by technical module and keep Core first", () => {
    const modules = combineGuides([telnyx], [setup, core]);
    assert.deepEqual(modules.map(m => m.id), ["connect", "connect_telnyx"]);
    assert.deepEqual(modules[1].pages, [{id: "user", guide: "user"}, {id: "setup", guide: "admin"}]);
    assert.deepEqual(combineGuides([telnyx], [])[0].pages, [{id: "user", guide: "user"}]);
    assert.deepEqual(combineGuides([], []), []);
});

test("repeated and empty heading slugs get unique destinations in document order", () => {
    const nodes = ["call", "call", "call-1", ""].map(id => ({id, tagName: "H3", textContent: "Call"}));
    const links = outline(nodes);
    assert.deepEqual(links.map(h => h.id), ["call", "call-1", "call-1-1", "section"]);
    assert.deepEqual(nodes.map(n => n.id), links.map(h => h.id));
    assert.equal(links[0].level, 3);
});
