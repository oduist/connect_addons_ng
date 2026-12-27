// Odoo 15 ships OWL 1.4.11. The mounted check needs it and jsdom on NODE_PATH:
//   npm install --prefix /tmp/owl1 @odoo/owl@1.4.11 jsdom
import test from "node:test"
import assert from "node:assert/strict"
import {readFileSync} from "node:fs"
import {createRequire} from "node:module"

const read = (file) => readFileSync(new URL("../static/src/components/brand/" + file, import.meta.url), "utf8")

test("the brand uses only what OWL 1 supports", () => {
    assert.doesNotMatch(read("brand.xml"), /\st-out=|\st-portal=/)
})

test("the brand mounts in OWL 1.4.11 and opens the dialog from the body", async (t) => {
    const require = createRequire(import.meta.url)
    let JSDOM, owlPath
    try {
        ({JSDOM} = require("jsdom"))
        owlPath = require.resolve("@odoo/owl").replace(/[^/]+$/, "owl.iife.js")
    } catch {
        return t.skip("install @odoo/owl@1.4.11 and jsdom, then set NODE_PATH")
    }
    const {window} = new JSDOM("<body></body>", {runScripts: "outside-only", pretendToBeVisual: true})
    window.eval(readFileSync(owlPath, "utf8") + "\nwindow.owl = owl")
    const {owl} = window
    let opened = 0
    window.HTMLElement.prototype.showModal = () => { opened++ }
    window.useService = () => ({getAll: () => [{xmlid: "connect_book.menu_connect_documentation"}]})
    window.eval(read("brand.js").replace(/^import .*$/gm, "").replace("export class", "window.ConnectBrand = class"))
    const qweb = new owl.QWeb()
    qweb.addTemplates(read("brand.xml").replace(/<\?xml[^>]*>/, ""))
    owl.Component.env = {qweb}
    await owl.mount(window.ConnectBrand, {target: window.document.body, props: {variant: "phone"}})
    const dialog = window.document.querySelector("dialog.o_connect_about")
    assert.equal(dialog.parentNode, window.document.body)
    assert.ok(dialog.querySelector(".o_connect_guide"))
    window.document.querySelector("button.o_connect_brand").click()
    assert.equal(opened, 1)
})
