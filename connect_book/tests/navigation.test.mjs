import test from "node:test";
import assert from "node:assert/strict";
import {installedElements} from "../static/src/book/catalog.js";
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


test("the table is an intersection of installed, authorized guides and their dependencies", () => {
    const phone = {...telnyx, stats: {lines: 42}, requires: ["connect", "connect_twilio"]};
    const cards = installedElements(combineGuides([phone], [setup, core]));
    assert.deepEqual(cards.map(card => card.symbol), ["Co", "Tx"]);
    assert.equal(cards[1].stats.lines, 42);
    assert.deepEqual(cards[1].dependencies.map(dep => dep.id), ["connect"]);
    assert.deepEqual(cards[1].pages.map(page => page.guide), ["user", "admin"]);
    const user = installedElements(combineGuides([phone], []));
    assert.deepEqual(user.map(card => card.id), ["connect_telnyx"]);
    assert.deepEqual(user[0].dependencies, []);
    assert.deepEqual(installedElements([]), []);
    const custom = installedElements([{...phone, id: "connect_custom", title: "Custom"}]);
    assert.equal(custom[0].label, "Custom");
    assert.equal(custom[0].pages[0].id, "user");
});
