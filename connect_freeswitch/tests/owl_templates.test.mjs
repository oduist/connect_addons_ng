/**
 * Odoo 15 ships Owl 1.4.11. It compiles a template on first use, so Owl 2
 * syntax passes every server test and then leaves the user without a phone.
 * Run locally with node --test connect_freeswitch/tests/owl_templates.test.mjs.
 */
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import test from "node:test";

const REPO = new URL("../../", import.meta.url);
const MODULES = ["connect_freeswitch", "connect_freeswitch_website"];

// QWeb.DIRECTIVE_NAMES and the hooks exported by Owl 1.4.11.
const DIRECTIVES = new Set([
    "as", "att", "attf", "call", "component", "debug", "elif", "else", "esc", "foreach", "if",
    "key", "log", "model", "name", "on", "props", "raw", "ref", "set", "slot", "tag", "transition",
    "translation", "value",
]);
const HOOKS = new Set([
    "onMounted", "onPatched", "onWillPatch", "onWillStart", "onWillUnmount", "onWillUpdateProps",
    "useComponent", "useContext", "useDispatch", "useEnv", "useExternalListener", "useGetters",
    "useRef", "useState", "useStore", "useSubEnv",
]);
const EXPRESSIONS = /^t-(?:att-|esc$|raw$|foreach$|if$|elif$|key$|value$|props$|on-)/;

/** Return what Owl 1 rejects in the templates of an XML document. */
function check(xml) {
    const errors = [];
    const stack = [];
    let template, roots;
    const root = () => stack.length === 2 && stack[1] === "t";
    const token = /<!--[\s\S]*?-->|<\?[\s\S]*?\?>|<(\/?)([\w.-]+)((?:\s+[^\s=>/]+\s*=\s*(?:"[^"]*"|'[^']*'))*)\s*(\/?)>|([^<]+)/g;
    let end = 0;
    for (const match of xml.matchAll(token)) {
        const [source, close, tag, attributes, empty, text] = match;
        assert.equal(match.index, end, `cannot read the XML at: ${xml.slice(end, end + 60)}`);
        end += source.length;
        const fail = message => errors.push(`${template}: ${message}`);
        if (!tag) {
            // Owl 1 counts a comment or a text next to the root element as another root.
            if (root() && (source.startsWith("<!--") || text?.trim())) roots++;
            continue;
        }
        if (close) {
            assert.equal(stack.pop(), tag);
            if (stack.length === 1 && roots !== 1) fail(`${roots} root nodes`);
            continue;
        }
        const attrs = [...attributes.matchAll(/([^\s=]+)\s*=\s*(?:"([^"]*)"|'([^']*)')/g)].map(
            ([, name, double, single]) => [name, (double ?? single).replaceAll("&gt;", ">")
                .replaceAll("&lt;", "<").replaceAll("&quot;", '"').replaceAll("&amp;", "&")]);
        if (stack.length === 1) {
            template = Object.fromEntries(attrs)["t-name"];
            roots = 0;
        } else if (root()) {
            roots++;
            // Without a root element the component cannot be rendered at all.
            if (attrs.some(([name]) => ["t-if", "t-foreach"].includes(name))) fail("conditional root node");
        }
        const component = /^[A-Z]/.test(tag);
        for (const [name, value] of attrs) {
            const directive = name.startsWith("t-") && name.slice(2).split(/[-.]/)[0];
            if (directive && !DIRECTIVES.has(directive)) fail(`unknown directive ${name}`);
            // Such as onClose.bind="close", which becomes an invalid object key.
            if (component && !directive && !/^[\w$]+$/.test(name)) fail(`invalid prop ${name}`);
            if (value && (EXPRESSIONS.test(name) || (component && !directive && !["class", "style"].includes(name)))) {
                const words = { and: "&&", or: "||", gt: ">", gte: ">=", lt: "<", lte: "<=" };
                const code = value.replace(/'[^']*'|\b(?:and|or|gte?|lte?)\b/g, word => words[word] || word);
                try {
                    new Function(`return (${code});`);
                } catch (error) {
                    fail(`${name}="${value}": ${error.message}`);
                }
            }
        }
        if (!empty) stack.push(tag);
        else if (stack.length === 1) fail("0 root nodes");
    }
    assert.equal(end, xml.length);
    assert.deepEqual(stack, []);
    return errors;
}

/** Files of the bundles that a manifest loads, with the * patterns resolved. */
function assets(module) {
    const manifest = readFileSync(new URL(`${module}/__manifest__.py`, REPO), "utf8");
    const paths = [...manifest.matchAll(/'(connect_freeswitch[^']*\/static\/src\/[^']+)'/g)].map(match => match[1]);
    return paths.flatMap(path => {
        if (!path.includes("*")) return [path];
        const base = path.slice(0, path.indexOf("*"));
        const extension = path.slice(path.lastIndexOf("."));
        return readdirSync(new URL(base, REPO), { recursive: true })
            .filter(file => file.endsWith(extension)).map(file => base + file);
    });
}

const files = extension => MODULES.flatMap(assets).filter(path => path.endsWith(extension))
    .map(path => [path, readFileSync(new URL(path, REPO), "utf8")]);

test("templates compile with the Owl version of Odoo 15", () => {
    const templates = files(".xml");
    assert.equal(templates.length, 3);
    for (const [path, xml] of templates) assert.deepEqual(check(xml), [], path);
});

test("components use hooks that Owl 1 has", () => {
    let used = 0;
    for (const [path, source] of files(".js")) {
        for (const [, names, owner] of source.matchAll(/const \{([^}]*)\} = owl(\.\w+)?;/g)) {
            for (const name of names.split(",").map(item => item.trim()).filter(Boolean)) {
                used++;
                assert.ok(owner === ".hooks" ? HOOKS.has(name) : !owner && name === "Component",
                    `${path}: ${name}`);
            }
        }
        assert.doesNotMatch(source, /from ["']@odoo\/owl["']/, path);
    }
    assert.ok(used);
});

test("the check notices Owl 2 syntax", () => {
    const bad = body => check(`<templates><t t-name="x" owl="1">${body}</t></templates>`).length;
    assert.equal(bad(`<div t-on-click="() => this.go(1)"><Child t-if="a and b" go="() => this.go()"/></div>`), 0);
    for (const body of [
        `<div t-out="value"/>`,
        `<div><t t-portal="'body'"><p/></t></div>`,
        `<div><Child onClose.bind="close"/></div>`,
        `<div t-if="state.open"/>`,
        `<div/><div/>`,
        `<!-- note --><div/>`,
        `<div t-esc="a b"/>`,
    ]) assert.equal(bad(body), 1, body);
});
