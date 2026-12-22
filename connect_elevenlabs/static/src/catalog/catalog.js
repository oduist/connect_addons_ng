/** @odoo-module **/

import { Component, onWillStart, onWillUnmount, useRef, useState } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

const FILE_LIMIT = 32 * 1024 * 1024;
const AREA = [
    ["", _t("All operations")], ["account", _t("Account & agents")],
    ["history", _t("Conversations")], ["tools", _t("Tools & knowledge")],
    ["quality", _t("Versions & tests")], ["channels", _t("Channels & campaigns")],
    ["speech", _t("Speech & voices")],
];
const GROUPS = [["path", _t("Resource")], ["query", _t("Options")], ["body", _t("Request body")]];

async function readFile(file) {
    return await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onerror = () => reject(new Error(_t("Unable to read this file.")));
        reader.onload = () => resolve({ filename: file.name, data: reader.result.split(",")[1] });
        reader.readAsDataURL(file);
    });
}

function typed(field, raw) {
    if (raw === "" || raw === undefined) {
        if (field.required) {
            throw new Error(_t("Enter a value for %s.", field.name));
        }
        return undefined;
    }
    const kinds = field.type.split("|");
    if (field.file) {
        return raw;
    }
    if (kinds.includes("string") && !(field.json && /^[\s]*[{[]/.test(raw))) {
        return raw;
    }
    try {
        return JSON.parse(raw);
    } catch {
        throw new Error(_t("Check the value of %s. Expected %s.", field.name, field.type));
    }
}

export class ApiCatalog extends Component {
    static template = "connect_elevenlabs.ApiCatalog";
    static props = { "*": true };

    setup() {
        this.orm = useService("orm");
        this.actions = useService("action");
        this.workspace = useRef("workspace");
        this.output = useRef("output");
        this.areas = AREA;
        this.catalog = [];
        this.blobURLs = [];
        this.state = useState({
            area: "", search: "", mode: "", busy: false, error: "", op: null,
            values: {}, nulls: {}, consent: {}, variant: 0, review: null, result: null, version: 0,
        });
        onWillStart(async () => {
            this.catalog = await this.orm.call("connect.settings", "elevenlabs_api_catalog", []);
            this.catalog.sort((a, b) => a.title.localeCompare(b.title));
            const initial = this.props.action.params?.operation || "get_models";
            this.select(this.catalog.find(op => op.name === initial) || this.catalog[0]);
        });
        onWillUnmount(() => this.resetBlob());
    }

    get filtered() {
        const { area, mode, search } = this.state;
        const terms = search.trim().toLowerCase().split(/\s+/);
        return this.catalog.filter(op => (!area || op.area === area) && (!mode || op.mode === mode) &&
            terms.every(term => (op.method + " " + op.name + " " + op.path + " " + op.title).toLowerCase().includes(term)));
    }

    get groups() {
        const { op, variant } = this.state;
        const result = [];
        for (const [group, label] of GROUPS) {
            const spec = group === "body" ? op.body?.[variant] : op[group + "_params"];
            const fields = Object.entries(spec || {}).map(([name, meta]) => {
                const kinds = meta.type.split("|");
                const json = kinds.includes("object") || kinds.includes("array") || kinds.includes("any");
                const file = kinds.includes("file") || kinds.includes("files");
                const options = meta.enum || (kinds.includes("boolean") ? ["true", "false"] : null);
                const secret = /(?:token|secret|password|api_key|^value$|^values$|reference_audio_base64)/i.test(name)
                    && !/(_id|next_page_token)$/.test(name);
                return { ...meta, group, name, key: group + "." + name, json, file, options, secret,
                    multiple: kinds.includes("files"),
                    nullable: group === "body" && kinds.includes("null") && !file && !op.multipart,
                    example: json ? JSON.stringify(meta.example ?? {}) : meta.type,
                    multiline: !secret && (json || ["text", "content", "description", "prompt"].includes(name)) };
            });
            fields.sort((a, b) => Number(Boolean(b.required)) - Number(Boolean(a.required)));
            if (fields.length) {
                result.push({ group, label, fields });
            }
        }
        return result;
    }

    get allowed() {
        const { op, consent } = this.state;
        return (!op.voice || consent.voice) && (!op.memory || consent.memory);
    }

    select(op, variant = 0) {
        if (this.state.busy || !op) {
            return;
        }
        this.clearResult();
        this.state.op = op;
        this.state.variant = variant;
        this.state.consent = {};
        this.state.values = {};
        this.state.nulls = {};
        this.state.version++;
        for (const { fields } of this.groups) {
            for (const field of fields) {
                if (field.const !== undefined) {
                    this.state.values[field.key] = String(field.const);
                }
            }
        }
        if (this.workspace.el) {
            this.workspace.el.scrollTop = 0;
        }
    }

    resetBlob() {
        this.blobURLs.forEach(url => URL.revokeObjectURL(url));
        this.blobURLs.length = 0;
    }

    mediaURL(download) {
        const bytes = Uint8Array.from(atob(download.data), c => c.charCodeAt(0));
        const url = URL.createObjectURL(new Blob([bytes], { type: download.type }));
        this.blobURLs.push(url);
        return url;
    }

    clearResult() {
        this.resetBlob();
        this.state.review = this.state.result = null;
        this.state.error = "";
    }

    change(key, value) {
        this.clearResult();
        this.state.values[key] = value;
    }

    toggleNull(key) {
        this.clearResult();
        this.state.nulls[key] = !this.state.nulls[key];
    }

    fillExample(field) {
        this.change(field.key, JSON.stringify(field.example ? JSON.parse(field.example) : {}, null, 2));
    }

    async upload(field, event) {
        this.change(field.key, undefined);
        const files = Array.from(event.target.files);
        if (!files.length) {
            return;
        }
        if (files.reduce((total, f) => total + f.size, 0) > FILE_LIMIT || files.some(f => !f.size)) {
            event.target.value = "";
            this.state.error = _t("Choose nonempty files up to 32 MiB in total.");
            return;
        }
        this.state.busy = true;
        try {
            const items = await Promise.all(files.map(readFile));
            this.change(field.key, field.multiple ? items : items[0]);
        } catch (error) {
            this.state.error = error.message;
        } finally {
            this.state.busy = false;
        }
    }

    params() {
        const result = {};
        for (const { group, fields } of this.groups) {
            const params = {};
            for (const field of fields) {
                const value = this.state.nulls[field.key] ? null : typed(field, this.state.values[field.key]);
                if (value !== undefined) {
                    params[field.name] = value;
                }
            }
            if (Object.keys(params).length || (group === "body" && this.state.op.required)) {
                result[group] = params;
            }
        }
        if (this.state.op.required && !result.body) {
            result.body = {};
        }
        return result;
    }

    async submit(confirm = false) {
        if (this.state.busy || !this.allowed || Boolean(this.state.review) !== confirm) {
            return;
        }
        const { op, consent, review } = this.state;
        this.state.busy = true;
        this.clearResult();
        try {
            const args = [op.name, this.params(), consent];
            if (op.review && !review) {
                const data = await this.orm.call("connect.settings", "elevenlabs_api_review", args);
                this.state.review = { ticket: data.ticket, text: JSON.stringify(data.preview, null, 2) };
            } else {
                const data = await this.orm.call("connect.settings", "elevenlabs_api_run",
                    [...args, review?.ticket || null]);
                const result = { next: data.next };
                if (data.download) {
                    result.file = op.name + "." + data.download.extension;
                    result.url = this.mediaURL(data.download);
                    result.audio = data.download.type.startsWith("audio/");
                    result.image = data.download.type === "image/png";
                }
                result.previews = (data.previews || []).map(({ id, track }) => ({ id, url: this.mediaURL(track) }));
                if (data.result !== undefined) {
                    result.text = JSON.stringify(data.result, null, 2);
                }
                this.state.result = result;
            }
        } catch (error) {
            this.state.error = error.data?.message || error.message || _t("Unable to complete this request.");
        } finally {
            this.state.busy = false;
            requestAnimationFrame(() => requestAnimationFrame(() => this.output.el?.scrollIntoView({ block: "start" })));
        }
    }

    nextPage() {
        const { name, value } = this.state.result.next;
        this.change("query." + name, String(value));
        return this.submit();
    }
}

registry.category("actions").add("connect_elevenlabs.api_catalog", ApiCatalog);
