import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const read = path => readFileSync(new URL(path, import.meta.url), "utf8");
const operations = JSON.parse(read("../api/operations.json"));
const source = read("../static/src/catalog/catalog.js")
    .replace(/^import .*$/gm, "").replace("export class", "class");
const ApiCatalog = new Function("Component", "_t", "registry", "useProps", "standardActionServiceProps",
    source + "\nreturn ApiCatalog;")(
    class {}, text => text, { category: () => ({ add() {} }) }, () => ({ action: {} }), {});

function open(name) {
    const form = new ApiCatalog();
    Object.assign(form, { state: {}, blobURLs: [], workspace: () => null });
    form.select({ name, ...operations[name] });
    return form;
}

test("updating a ticket archives it only on request", () => {
    const form = open("update_ticket");
    form.state.values["path.ticket_id"] = "case-1";
    assert.deepEqual(form.params(), { path: { ticket_id: "case-1" }, body: {} });
    form.state.values["body.archived"] = "true";
    assert.equal(form.params().body.archived, true);
    const field = form.groups.flatMap(group => group.fields).find(item => item.name === "archived");
    assert.deepEqual(field.options, ["true"]);
});

test("required constants stay preselected", () => {
    const form = open("generate");
    form.state.values["body.prompt"] = "Calm piano";
    const { body } = form.params();
    assert.equal(body.model_id, "music_v2");
    assert.equal(body.force_instrumental, true);
});

test("changing a filter after paging starts from the first page", () => {
    const form = open("list_tickets");
    form.submit = () => {};
    form.state.result = { next: { name: "cursor", value: "c2" } };
    form.nextPage();
    assert.equal(form.params().query.cursor, "c2");
    form.state.result = { next: { name: "cursor", value: "c3" } };
    form.nextPage();
    assert.equal(form.params().query.cursor, "c3");
    form.change("query.status", "open");
    assert.equal(form.state.values["query.cursor"], undefined);
    form.change("query.cursor", "typed");
    form.change("query.status", "");
    assert.equal(form.params().query.cursor, "typed");
});

test("group usage limits send numbers and keep the unlimited keyword", () => {
    const form = open("update_workspace_group_usage_limit");
    for (const { fields } of form.groups) {
        for (const field of fields.filter(item => item.required)) {
            form.state.values[field.key] = "group-1";
        }
    }
    form.state.values["body.usage_limit"] = "1000";
    assert.equal(form.params().body.usage_limit, 1000);
    form.state.values["body.usage_limit"] = "unlimited";
    assert.equal(form.params().body.usage_limit, "unlimited");
});
