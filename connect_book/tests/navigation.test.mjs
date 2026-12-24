import test from "node:test";
import assert from "node:assert/strict";
import {currentPage, installedElements} from "../static/src/book/catalog.js";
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

test("VoiceTel appears as an independent provider with its own guide", () => {
    const phone = {id: "connect_voicetel", pages: [{id: "browser-phone"}], requires: ["connect"]};
    const [, card] = installedElements([phone, core]);
    assert.equal(card.family, "providers");
    assert.equal(card.label, "VoiceTel");
    assert.equal(card.pages[0].id, "browser-phone");
    assert.deepEqual(card.dependencies.map(dep => dep.id), ["connect"]);
});

test("an integration never creates an extra tile or reveals a restricted parent", () => {
    const sale = {id: "connect_telnyx_sale", title: "Sales", pages: [{id: "quote"}]};
    const [only] = installedElements([sale]);
    assert.equal(only.id, telnyx.id);
    assert.equal(only.childOnly, true);
    assert.equal(only.pages[0].id, "quote");
    assert.equal(only.stats, undefined);
    const cards = installedElements([sale, telnyx]);
    assert.equal(cards.length, 1);
    assert.deepEqual(cards[0].integrations.map(m => m.id), [sale.id]);
    assert.deepEqual(cards[0].pages, telnyx.pages);
    assert.deepEqual(installedElements([telnyx])[0].integrations, []);
});

test("old page links map to current modules without guessing by suffix", () => {
    assert.equal(currentPage("connect_sale_telnyx/user/a.md"), "connect_telnyx_sale/user/a.md");
    assert.equal(currentPage("connect_elevenlabs_knowledge/index.md"), "connect_elevenlabs/knowledge/index.md");
    assert.equal(currentPage("connect_custom/index.md"), "connect_custom/index.md");
    assert.equal(currentPage(null), undefined);
});

test("Hindsight groups its Sales guide under one memory tile", () => {
    const base = {id: "connect_hindsight", pages: [{id: "setup"}]};
    const sales = {id: "connect_hindsight_sale", pages: [{id: "events"}]};
    const cards = installedElements([sales, base]);
    assert.deepEqual(cards.map(card => card.id), [base.id]);
    assert.equal(cards[0].label, "Hindsight");
    assert.equal(cards[0].symbol, "Hs");
    assert.equal(cards[0].family, "memory");
    assert.deepEqual(cards[0].integrations.map(child => child.id), [sales.id]);
});
