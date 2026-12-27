import test from "node:test"
import assert from "node:assert/strict"
import {readFileSync} from "node:fs"
import {runInNewContext} from "node:vm"

const read = (path) => readFileSync(new URL("../static/src/" + path, import.meta.url), "utf8")

const template = read("components/tray/tray.xml")
const styles = read("components/tray/tray.scss")
const button = template.match(/<button[^>]*class="hang-up-popup"[^>]*>/)[0]
const attribute = (name) => button.match(new RegExp(`${name}="([^"]*)"`))[1]

/** Mount the real component on a fake bus. */
function mount() {
    const listeners = {}, triggered = []
    const bus = {
        addEventListener: (name, callback) => { listeners[name] = callback },
        trigger: (name) => triggered.push(name),
    }
    const source = read("js/utils.js") + read("components/tray/tray.js")
    const Tray = runInNewContext(
        source.replace(/^import .*$/gm, "").replace(/^export /gm, "") + "\nPhoneSysTray", {
            // OWL calls setup() after the constructor has finished.
            owl: {
                Component: class { constructor(props) { this.props = props } setup() {} },
                hooks: {useState: (value) => value, onMounted: (callback) => callback(), onWillStart() {}},
            },
            navigator: {userAgent: "Chrome"},
            useService: () => ({add() {}}),
        })
    const tray = new Tray({bus})
    tray.setup()
    return {
        tray, triggered,
        setState: (isDisplay, inCall) => listeners.busTraySetState({detail: {isDisplay, inCall}}),
        // The condition and the handler come from the template, so the test follows its bindings.
        shown: () => Boolean(runInNewContext(attribute("t-if").replace(/ and /g, " && "), {state: tray.state})),
        click: () => tray[attribute("t-on-click")](),
    }
}

test("the tray offers to hang up only during a call with the panel hidden", () => {
    const {shown, setState} = mount()
    assert.equal(shown(), false)
    for (const [isDisplay, inCall, expected] of [
        [false, true, true], [true, true, false], [true, false, false], [false, false, false],
    ]) {
        setState(isDisplay, inCall)
        assert.equal(shown(), expected, `isDisplay=${isDisplay} inCall=${inCall}`)
    }
})

test("the tray button hangs up the call and disappears", () => {
    const {shown, setState, click, triggered} = mount()
    setState(false, true)
    click()
    assert.deepEqual(triggered, ["busPhoneHangUp"])
    assert.equal(shown(), false)
})

test("the tray styles apply to the wrapper the template renders", () => {
    const wrapper = template.match(/t-name="connect_asterisk\.menu"[^>]*class="([^"]*)"/)[1]
    const classes = wrapper.split(" ")
    assert.ok(styles.startsWith(`.${classes[0]} {`))
    assert.ok(!classes.includes("connect-tray"))
    // Odoo 15 removes the browser's button look only inside `.dropdown`.
    assert.ok(classes.includes("dropdown"))
})
