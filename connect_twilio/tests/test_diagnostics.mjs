import test from "node:test"
import assert from "node:assert/strict"
import {voiceDiagnostic} from "../static/src/components/phone/phone/diagnostics.js"

test("Only a local explanation and a numeric Twilio code reach the console", () => {
    const marker = "sensitive SIP value"
    for (const code of [31202, 51000, "31202", marker, 1234567, -1, null, undefined]) {
        const diagnostic = voiceDiagnostic({name: marker, code, message: marker, explanation: marker,
            originalError: new Error(marker)})
        assert.equal(JSON.stringify(diagnostic).includes(marker), false)
        assert.equal(diagnostic.code, [31202, 51000].includes(code) ? code : undefined)
    }
    assert.match(voiceDiagnostic({code: 31202}).reason, /signature rejected/)
    assert.match(voiceDiagnostic({code: 31401}).reason, /Microphone permission denied/)
    assert.equal(typeof voiceDiagnostic(null).reason, "string")
})
