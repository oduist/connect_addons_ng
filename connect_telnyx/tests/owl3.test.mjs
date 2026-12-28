import test from "node:test"
import assert from "node:assert/strict"
import {readdirSync, readFileSync} from "node:fs"

const addons = new URL("../../", import.meta.url)
const files = readdirSync(addons).filter(name => name.startsWith("connect_telnyx")).flatMap(name => {
    const root = new URL(name + "/static/src/", addons)
    try {
        return readdirSync(root, {recursive: true}).map(path => new URL(path, root))
    } catch (error) {
        if (error.code === "ENOENT") return []
        throw error
    }
})
const read = extension => files.filter(file => file.pathname.endsWith(extension))
    .map(file => [file.pathname.slice(addons.pathname.length), readFileSync(file, "utf8")])

test("client code uses no Owl 2 API removed in Odoo 20", () => {
    const sources = read(".js")
    assert.ok(sources.length > 20)
    for (const [name, source] of sources) {
        assert.doesNotMatch(source, /\b(useState|useRef|useExternalListener|reactive)\(|\bstatic (props|defaultProps)\b/, name)
    }
})

test("templates reach component members through this", () => {
    const templates = read(".xml")
    assert.ok(templates.length > 10)
    for (const [name, source] of templates) {
        assert.doesNotMatch(source, /\bt-(esc|model)\b/, name)
        for (const [, value] of source.matchAll(/\bt-[\w.-]+="([^"]*)"/g)) {
            assert.doesNotMatch(value, /(?<![\w.$'])(state|props|env)\./, name)
        }
        for (const [, value] of source.matchAll(/\bt-on-[\w.-]+="(\w+)"/g)) {
            // A bare name is only valid for a value kept with t-set.
            assert.match(source, new RegExp('t-set="' + value + '"'), name)
        }
    }
})

test('the navbar phone icon uses the color of the other navbar entries', () => {
    const style = readFileSync(new URL('../static/src/components/phone/tray/tray.scss', import.meta.url), 'utf8')
    assert.match(style, /color: var\(--NavBar-entry-color, #\{\$o-navbar-entry-color\}\)/)
    assert.doesNotMatch(style, /color: inherit/)
})
