import test from "node:test";
import assert from "node:assert/strict";
import {indexGuide, searchGuide} from "../static/src/book/search.js";

const modules = [{
    id: "phone", title: "Phone",
    pages: [
        {id: "guide", title: "Call handling", html: [
            {text: "Start here", heading: true},
            {text: "A quick start."},
            {text: "Review conversations", heading: true},
            {text: "Open the AI\nCall  Quality list."},
            {text: "Refresh AI Call Quality."},
            {text: "Review conversations", heading: true},
            {text: "Also see AI Call Quality."},
        ]},
        {id: "calls", title: "Recent calls", html: [{text: "Réunion · Позвонить"}]},
    ],
}];
const guide = indexGuide(modules, (blocks) => blocks);
const find = (term) => searchGuide(guide, term);

test("module and page title matches keep their original destinations", () => {
    assert.deepEqual(find("  phOne ")[0].pages.map((p) => p.id), ["guide", "calls"]);
    assert.deepEqual(find("RECENT")[0].pages, [{id: "calls", title: "Recent calls", hits: []}]);
    assert.equal(find("absent").length, 0);
    assert.equal(find("q").length, 0);
});

test("body matches jump to the first block in each section, even with repeated headings", () => {
    const [page] = find("AI   call quality")[0].pages;
    assert.equal(page.id, "guide");
    assert.deepEqual(page.hits.map((hit) => hit.position), [3, 6]);
    const hit = page.hits[0];
    assert.equal(hit.title, "Review conversations");
    assert.equal(hit.before + hit.match + hit.after, "Open the AI Call Quality list.");
    assert.equal(hit.match, "AI Call Quality");
    assert.deepEqual(find("review")[0].pages[0].hits.map((h) => h.position), [2, 5]);
    assert.equal(find("Start here")[0].pages[0].hits[0].position, 0);
});

test("matching is literal, case insensitive and Unicode aware", () => {
    assert.equal(find("RE\u0301UNION")[0].pages[0].id, "calls");
    assert.equal(find("ПОЗВОНИТЬ")[0].pages[0].hits[0].match, "Позвонить");
    assert.deepEqual(find(".*"), []);
    assert.deepEqual(find("([)"), []);
});

test("direct heading matches precede mentions in earlier pages or modules", () => {
    const extended = indexGuide([...modules, {id: "review", title: "Reviews", pages: [
        {id: "overview", title: "Overview", html: [{text: "Use AI Call Quality", heading: true}]},
        {id: "metrics", title: "Metrics", html: [
            {text: "View AI Call Quality."}, {text: "AI Call Quality", heading: true},
        ]},
    ]}], (blocks) => blocks);
    const results = searchGuide(extended, "ai call quality");
    assert.deepEqual(results.map((m) => m.id), ["review", "phone"]);
    assert.deepEqual(results[0].pages.map((p) => p.id), ["metrics", "overview"]);
    assert.equal(results[0].pages[0].hits[0].position, 1);
});

test("each reader searches only its own response and keeps excerpts short", () => {
    const other = indexGuide([{id: "admin", title: "Setup", pages: [
        {id: "setup", title: "Installation", html: [{text: "x".repeat(90) + "admin secret" + "y".repeat(90)}]},
    ]}], (blocks) => blocks);
    const [hit] = searchGuide(other, "admin secret")[0].pages[0].hits;
    assert.ok(hit.before.startsWith("…") && hit.before.length <= 35);
    assert.ok(hit.after.endsWith("…") && hit.after.length <= 55);
    assert.equal(find("admin secret").length, 0);
    assert.equal(searchGuide(other, "AI Call Quality").length, 0);
});

test("list items keep inline phrases and leave nested blocks to their own results", (t) => {
    const text = (textContent, nodeName = "#text") => ({textContent, nodeName});
    const item = {tagName: "LI", textContent: "", childNodes: [
        text("Open "), text("Settings", "STRONG"), text(", General."),
        text("WarningDo not restart", "DIV"), text("FieldValue", "TABLE"), text("Quoted", "BLOCKQUOTE"),
        text("Then save."),
    ]};
    globalThis.document = {createElement: () => ({content: {querySelectorAll: () => [item]}})};
    t.after(() => delete globalThis.document);
    const index = indexGuide([{id: "m", title: "M", pages: [{id: "p", title: "P", html: ""}]}]);
    assert.equal(index[0].pages[0].blocks[0].text, "Open Settings, General. Then save.");
});
