// Odoo 15 ships OWL 1.4.11. Compile the templates of this module with it:
//   npm install --prefix /tmp/owl1 @odoo/owl@1.4.11 jsdom
//   NODE_PATH=/tmp/owl1/node_modules node --test connect_voicetel/tests/*.test.mjs
import test from "node:test"
import assert from "node:assert/strict"
import {readdirSync, readFileSync} from "node:fs"
import {createRequire} from "node:module"

const root = new URL("../static/src/components/", import.meta.url)
const files = readdirSync(root, {recursive: true}).filter((file) => file.endsWith(".xml"))
const source = (file) => readFileSync(new URL(file, root), "utf8")

test("templates use only what OWL 1 supports", () => {
    assert.ok(files.length === 4)
    for (const file of files) {
        assert.doesNotMatch(source(file), /\st-out=|\st-portal=|\s[\w-]+\.bind=|<Dialog\b/, file)
    }
})

test("every template compiles with OWL 1.4.11", (t) => {
    const require = createRequire(import.meta.url)
    let JSDOM, owlPath
    try {
        ({JSDOM} = require("jsdom"))
        owlPath = require.resolve("@odoo/owl").replace(/[^/]+$/, "owl.iife.js")
    } catch {
        return t.skip("install @odoo/owl@1.4.11 and jsdom, then set NODE_PATH")
    }
    const {window} = new JSDOM("<body/>", {runScripts: "outside-only", pretendToBeVisual: true})
    window.eval(readFileSync(owlPath, "utf8") + "\nwindow.owl = owl")
    assert.equal(window.owl.__info__.version, "1.4.11")
    const qweb = new window.owl.QWeb()
    for (const file of files) qweb.addTemplates(source(file).replace(/<\?xml[^>]*>/, ""))
    const names = files.flatMap((file) => [...source(file).matchAll(/t-name="([^"]+)"/g)].map((m) => m[1]))
    assert.ok(names.length === 4)
    for (const name of names) {
        assert.doesNotThrow(() => qweb._compile(name, {elem: qweb.templates[name].elem}), name)
    }
})
