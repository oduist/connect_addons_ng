import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";

test("the templates avoid syntax that OWL 1 cannot compile", () => {
    for (const name of ["alchemy", "book"]) {
        const xml = readFileSync(new URL(`../static/src/book/${name}.xml`, import.meta.url), "utf8");
        assert.doesNotMatch(xml, /\bt-(out|portal|tag|props|call-slot)=|\.bind=/, name);
    }
});

test("the viewer declares no wildcard props, which OWL 1 rejects in developer mode", () => {
    const js = readFileSync(new URL("../static/src/book/book.js", import.meta.url), "utf8");
    assert.doesNotMatch(js, /static props = \{\s*"\*"/);
});
