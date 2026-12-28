/** @odoo-module **/

import { Component, onWillStart, onWillUnmount, proxy, signal, useProps } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { telephoneWav } from "./hold";

const FILE_LIMIT = 32 * 1024 * 1024;
const AREA = [
    ["", _t("All operations")], ["account", _t("Account & agents")],
    ["history", _t("Conversations")], ["tools", _t("Tools & knowledge")],
    ["quality", _t("Versions & tests")], ["channels", _t("Channels & campaigns")],
    ["speech", _t("Speech & voices")],
    ["reception", _t("Reception")], ["support", _t("Customer Support")],
    ["hold", _t("Music on Hold")], ["training", _t("Narration & instructions")],
    ["dubbing", _t("Dubbing & localization")], ["governance", _t("Workspace & limits")],
    ["reseller", _t("Reception reseller")],
];
const SHORTCUTS = {
    reception: ["smb_get_agent_info", "smb_list_products", "smb_list_services", "smb_list_locations",
        "smb_list_staff", "smb_list_customer_facing_agents", "reception_list_conversations"],
    support: ["list_tickets", "create_ticket", "get_ticket", "list_ticket_tags", "list_ticket_sla_policies"],
    training: ["get_projects", "add_project", "create_text_to_speech_generation", "dubbing_project_list"],
    dubbing: ["dubbing_project_list", "dubbing_project_create", "get_projects"],
    hold: ["post_agent_hold_audio_route"],
    reseller: ["smb_list_reseller_workspaces", "smb_list_reseller_workspaces_usage", "smb_list_reseller_invoices"],
    governance: ["get_workspace_members", "get_groups_endpoint", "get_workspace_audit_logs"],
};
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
    if (field.file || field.requester) {
        return raw;
    }
    if (field.seconds) {
        return Math.round(Number(raw) * 1000);
    }
    if (kinds.includes("integer") && kinds.includes("string") && /^\s*\d+\s*$/.test(raw)) {
        return Number(raw);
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
    props = useProps(standardActionServiceProps);

    setup() {
        this.orm = useService("orm");
        this.actions = useService("action");
        this.workspace = signal.ref();
        this.output = signal.ref();
        this.areas = AREA;
        this.catalog = [];
        this.blobURLs = [];
        this.state = proxy({
            area: "", search: "", mode: "", busy: false, error: "", op: null,
            values: {}, nulls: {}, consent: {}, variant: 0, review: null, result: null, version: 0,
        });
        onWillStart(async () => {
            this.catalog = await this.orm.call("connect.settings", "elevenlabs_api_catalog", []);
            this.catalog.sort((a, b) => a.title.localeCompare(b.title));
            const initial = this.props.action.params || {};
            this.state.area = initial.area || "";
            this.select(this.catalog.find(op => op.name === (initial.operation || "get_models")) || this.catalog[0],
                0, initial);
        });
        onWillUnmount(() => this.resetBlob());
    }

    get shortcuts() {
        return (SHORTCUTS[this.state.op.area] || [])
            .map(name => this.catalog.find(item => item.name === name))
            .filter(item => item && item.name !== this.state.op.name);
    }

    follow(entry) {
        const op = this.catalog.find(item => item.name === entry.operation);
        if (!op || this.state.busy) {
            return;
        }
        this.state.area = op.area;
        this.state.search = this.state.mode = "";
        this.select(op, 0, entry);
    }

    useHold() {
        this.follow({
            operation: "post_agent_hold_audio_route",
            path: { agent_id: this.props.action.params?.agent },
            body: { hold_audio_file: this.state.result.hold },
        });
    }

    async downloadWav() {
        const result = this.state.result;
        if (this.state.busy || !result?.hold) {
            return;
        }
        this.state.busy = true;
        try {
            if (!result.wav) {
                // decodeAudioData resamples to the context rate without playing the file.
                const context = new OfflineAudioContext(1, 1, 8000);
                const bytes = Uint8Array.from(atob(result.hold.data), c => c.charCodeAt(0));
                const decoded = await context.decodeAudioData(bytes.buffer);
                if (this.state.result !== result) {
                    return;
                }
                result.wav = URL.createObjectURL(new Blob([telephoneWav(decoded)], { type: "audio/wav" }));
                this.blobURLs.push(result.wav);
            }
            const link = document.createElement("a");
            link.href = result.wav;
            link.download = "hold-music-8000.wav";
            link.click();
        } catch {
            this.state.error = _t("Cannot decode this clip in your browser. Download the MP3 instead.");
        } finally {
            this.state.busy = false;
        }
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
                const requester = op.name === "create_ticket" && name === "requester";
                const json = !requester && (kinds.includes("object") || kinds.includes("array") || kinds.includes("any"));
                const file = kinds.includes("file") || kinds.includes("files");
                // A nullable constant such as "archived" is an optional action, not a format selector.
                const preset = meta.const !== undefined && !kinds.includes("null");
                const options = meta.enum || (meta.const !== undefined && !preset ? [String(meta.const)] : null) || (kinds.includes("boolean") ? ["true", "false"] : null);
                const secret = /(?:token|secret|password|api_key|^value$|^values$|reference_audio_base64)/i.test(name)
                    && !/(_id|next_page_token)$/.test(name);
                const seconds = op.name === "generate" && name === "music_length_ms";
                const fixed = (op.name === "generate" && meta.const !== undefined) ||
                    (["create_ticket", "create_ticket_message"].includes(op.name) && name === "author");
                return { ...meta, group, name, key: group + "." + name, json, file, options, secret, seconds, fixed,
                    requester, preset, multiple: kinds.includes("files"),
                    nullable: group === "body" && kinds.includes("null") && !file && !op.multipart,
                    example: json ? JSON.stringify(meta.example ?? {}) : meta.type,
                    multiline: !secret && (json || ["text", "content", "description", "prompt"].includes(name)
                        || (op.name === "create_ticket_message" && name === "body")) };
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
        return !op.blocked && (op.area !== "reception" || Boolean(op.target)) &&
            ["voice", "memory", "media_rights", "contact", "impact"].every(key => !op[key] || consent[key]);
    }

    select(op, variant = 0, defaults = {}) {
        if (this.state.busy || !op) {
            return;
        }
        this.clearResult();
        this.state.op = op;
        this.state.variant = variant;
        this.state.consent = {};
        this.pageKey = null;
        this.state.values = {};
        this.state.nulls = {};
        this.state.version++;
        for (const { fields } of this.groups) {
            for (const field of fields) {
                const preset = defaults[field.group]?.[field.name];
                if (field.preset) {
                    this.state.values[field.key] = String(field.const);
                } else if (field.fixed) {
                    this.state.values[field.key] = JSON.stringify({ type: "human_agent" });
                } else if (field.requester) {
                    this.state.values[field.key] = preset || { type: "email" };
                } else if (preset !== undefined && preset !== null) {
                    this.state.values[field.key] = field.file ? preset :
                        (typeof preset === "object" ? JSON.stringify(preset, null, 2) : String(preset));
                } else if (field.seconds) {
                    this.state.values[field.key] = "30";
                } else if (op.name === "create_ticket_message" && field.name === "visibility") {
                    this.state.values[field.key] = "internal";
                } else if (op.name === "post_agent_hold_audio_route" && field.name === "agent_id") {
                    this.state.values[field.key] = this.props.action.params?.agent || "";
                }
            }
        }
        if (this.workspace()) {
            this.workspace().scrollTop = 0;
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

    setConsent(key, checked) {
        this.state.consent[key] = checked;
        this.clearResult();
    }

    clearResult() {
        this.resetBlob();
        this.state.review = this.state.result = null;
        this.state.error = "";
    }

    invalidateDraft() {
        this.clearResult();
        if (this.state.op.contact) {
            this.state.consent.contact = false;
        }
    }

    change(key, value) {
        this.invalidateDraft();
        if (this.pageKey && key !== this.pageKey) {
            // The page reached with "Next page" belongs to the previous filters.
            delete this.state.values[this.pageKey];
            this.pageKey = null;
        }
        this.state.values[key] = value;
    }

    editRequester(key, name, value) {
        // A change of directory must not reuse a previous recipient's identifiers.
        const requester = name === "type" ? {} : { ...this.state.values[key] };
        if (value) {
            requester[name] = value;
        } else {
            delete requester[name];
        }
        this.change(key, requester);
    }

    toggleNull(key) {
        this.invalidateDraft();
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
                const result = { next: data.next, followups: data.followups || [], localAction: data.local_action };
                if (data.download) {
                    result.file = (op.name === "generate" ? "hold-music" : op.name) + "." + data.download.extension;
                    if (op.name === "generate" && data.download.data) {
                        result.hold = { filename: result.file, data: data.download.data };
                    }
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
            requestAnimationFrame(() => requestAnimationFrame(() => this.output()?.scrollIntoView({ block: "start" })));
        }
    }

    nextPage() {
        const { name, value } = this.state.result.next;
        const key = "query." + name;
        this.change(key, String(value));
        this.pageKey = key;
        return this.submit();
    }
}

registry.category("actions").add("connect_elevenlabs.api_catalog", ApiCatalog);
