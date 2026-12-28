import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {registerHooks} from "node:module";

// Load the viewer without Odoo: imports resolve to the stubs below.
const stubs = `
const web = globalThis.bookTest;
export const Component = class {};
export const useState = value => value;
export const useRef = () => web.content;
export const onWillStart = fn => web.hooks.start = fn;
export const onMounted = fn => web.hooks.mounted = fn;
export const useEffect = () => {};
export const markup = value => value;
export const registry = {category: () => ({add() {}})};
const services = {
    rpc: async () => ({modules: web.modules}),
    user: {userId: 2, hasGroup: async () => false},
    router: web.router,
};
export const useService = name => services[name];
export const session = {db: "test", uid: 2};
export const browser = {localStorage: {getItem: () => null, setItem() {}}};
export const ConnectBrand = {};
export const Alchemy = {};
`;
registerHooks({
    resolve(name, context, next) {
        if (name.startsWith("@") || name === "./alchemy") {
            return {url: "data:text/javascript," + encodeURIComponent(stubs), shortCircuit: true};
        }
        return next(/^\.\/\w+$/.test(name) ? name + ".js" : name, context);
    },
});

const web = globalThis.bookTest = {
    hooks: {}, content: {el: null},
    modules: [{id: "connect", title: "Core", pages: [{id: "connect/user/calls.md", title: "Calls", html: ""}]}],
    router: {current: {hash: {}}, updates: [], pushState(state) { this.updates.push(state); }, replaceState() {}},
};
const {BookApp} = await import("../static/src/book/book.js");

async function open(current) {
    Object.assign(web.router, {current: {hash: current}, updates: []});
    const app = new BookApp();
    app.setup();
    await web.hooks.start();
    web.hooks.mounted();
    return app;
}

test("a shared page stays in the URL when Odoo resets it on mount", async () => {
    await open({book_page: "connect/user/calls.md", book_section: "transfer"});
    assert.deepEqual(web.router.updates, [{book_page: "connect/user/calls.md", book_section: "transfer"}]);
    await open({});
    await open({book_page: "connect/admin/security.md"});
    assert.deepEqual(web.router.updates, []);
});

test("a section link prefers the heading over a page title with the same ID", async () => {
    const app = await open({book_page: "connect/user/calls.md"});
    const scrolled = [];
    const node = name => ({
        id: "overview", scrollIntoView: () => scrolled.push(name), getBoundingClientRect: () => ({top: 0}),
    });
    web.content.el = {
        scrollTop: 0, getBoundingClientRect: () => ({top: 0}),
        querySelectorAll: selector => selector.startsWith("img") ? [] : [node("section")], querySelector: () => node("title"),
    };
    globalThis.CSS = {escape: value => value};
    app.heading = "overview";
    app.moveToTarget();
    assert.deepEqual(scrolled, ["section"]);
    web.content.el = null;
});

test("a jump is repeated once the embedded images above the target have loaded", async () => {
    const app = await open({book_page: "connect/user/calls.md"});
    const scrolled = [];
    const node = id => ({
        id, scrollIntoView: () => scrolled.push(id), getBoundingClientRect: () => ({top: 0}),
    });
    const headings = [node("setup"), node("transfer")];
    let loaded = [];
    web.content.el = {
        scrollTop: 0, getBoundingClientRect: () => ({top: 0}),
        querySelectorAll: selector => selector.startsWith("img") ? [
            {complete: true}, {complete: false, addEventListener: (type, fn) => { loaded.push(fn); }},
        ] : headings,
    };
    const finish = async () => {
        loaded.forEach(fn => fn());
        loaded = [];
        await new Promise(setImmediate);
    };
    app.heading = "transfer";
    app.moveToTarget();
    assert.deepEqual(scrolled, ["transfer"]);
    await finish();
    assert.deepEqual(scrolled, ["transfer", "transfer"]);
    // A newer destination wins over the one that still waits for its images.
    app.heading = "transfer";
    app.moveToTarget();
    app.heading = "";
    app.moveToTarget();
    await finish();
    assert.equal(scrolled.length, 3);
    web.content.el = null;
});

test("a link the Book cannot follow leaves the URL alone", async () => {
    const app = await open({});
    let prevented = false;
    app.onContentClick({
        target: {closest: selector => selector === "a[href^='#']" ? {dataset: {}} : null},
        preventDefault: () => { prevented = true; },
    });
    assert.ok(prevented);
    assert.deepEqual(web.router.updates, []);
});

test("Enter that confirms an input method leaves the article open", async () => {
    const app = await open({});
    app.state.search = "calls";
    let prevented = false;
    const ev = {key: "Enter", isComposing: true, preventDefault: () => { prevented = true; }};
    app.lastQuery = "calls";
    app.lastMatches = [{id: "connect", pages: [{id: "connect/user/calls.md"}]}];
    app.onSearchKey(ev);
    assert.equal(app.state.activeId, null);
    assert.equal(prevented, false);
    app.onSearchKey({...ev, isComposing: false});
    assert.equal(app.state.activeId, "connect/user/calls.md");
    assert.ok(prevented);
});

test("a scroll event after returning to the catalog is ignored", async () => {
    const app = await open({});
    web.content.el = null;
    app.onScroll();
    assert.equal(app.state.section, "");
});

test("general styles do not override search hits in code and catalog results", () => {
    const read = name => readFileSync(new URL(`../static/src/book/${name}.scss`, import.meta.url), "utf8");
    // Light code text needs the dark surface, also while the sample is highlighted.
    assert.match(read("book"), /\n {8}pre \{[^}]*&\.o_connect_book_hit \{\s*background: #1e1e1e;/);
    // The catalog resets the padding of every button.
    const search = read("alchemy").split("\n    .al_search {")[1].split("\n    }\n")[0];
    assert.match(search, /\.o_connect_book_page_link \{ padding:/);
    assert.match(search, /\.o_connect_book_section \{ padding:/);
});

test("fields keep readable text and table columns keep whole words", () => {
    const read = name => readFileSync(new URL(`../static/src/book/${name}.scss`, import.meta.url), "utf8");
    // Odoo fields are transparent, so text and background must be set together.
    assert.match(read("alchemy"), /\n {8}input \{[^}]*color:var\(--text\); background:var\(--surface\);/);
    assert.match(read("book"), /\.form-control, \.form-select \{\s*color: #212529;\s*background-color: #fff;/);
    assert.match(read("book"), /mark \{[^}]*color: #212529;/);
    // "anywhere" is inherited from the article and shrinks columns to letters.
    assert.match(read("book"), /\n {8}table \{[^}]*overflow-x: auto;\s*overflow-wrap: break-word;/);
});
