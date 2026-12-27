/** @odoo-module **/

// Editorial order, shorthand and one-sentence introductions for the table.
// Navigation, direct dependencies and URLs come from the addons.
export const families = {
  core: [
    ['connect', 'Co', 'Core', 'Keep calls, messages, recordings and contacts together across all your phone providers.'],
    ['book', 'Bk', 'Book', 'Read guides for your installed modules without leaving Odoo.'],
  ],
  providers: [
    ['twilio', 'Tw', 'Twilio', 'Configure numbers, call flows, WhatsApp and recording storage for Twilio.'],
    ['telnyx', 'Tx', 'Telnyx', 'Route incoming calls, set up web phones and manage messaging and voice assistants.'],
    ['voicetel', 'Vt', 'VoiceTel', 'Route VoiceML calls, register a SIP phone in your browser and send SMS from Odoo.'],
    ['freeswitch', 'Fs', 'FreeSWITCH', 'Run a self-hosted phone system with gateways, queues and browser calling.'],
    ['asterisk', 'Ast', 'Asterisk', 'Connect an existing Asterisk PBX to Odoo for calls, contacts and recordings.'],
    ['3cx', '3X', '3CX', 'Identify callers, log conversations and dial through your existing 3CX system.'],
    ['8x8', '8x', '8x8', 'Set up calling, messaging and call routing through 8x8.'],
    ['infobip', 'Ib', 'Infobip', 'Bring web calling, SMS and WhatsApp conversations into Odoo.'],
    ['bird', 'Bd', 'Bird', 'Send messages, call contacts and track delivery with Bird.'],
    ['vonage', 'Vo', 'Vonage', 'Build voice menus, configure browser calls and send text messages.'],
    ['livekit', 'Lk', 'LiveKit', 'Host video rooms, connect a SIP trunk and run voice agents.'],
  ],
  memory: [
    ['hindsight', 'Hs', 'Hindsight', 'Bring context from earlier conversations into each customer record.'],
  ],
  agents: [
    ['copilot', 'Cp', 'AI Copilot', 'Read private suggestions and captions during a call.'],
    ['elevenlabs', 'El', 'ElevenLabs', 'Answer calls with a voice agent, use Odoo tools and transfer callers to staff.'],
    ['dograh', 'Dg', 'Dograh', 'Route FreeSWITCH calls to Dograh voice agents.'],
    ['pipecat', 'Pc', 'Pipecat', 'Choose speech and language models for a self-hosted FreeSWITCH voice agent.'],
  ],
  apps: [
    ['crm', 'Cr', 'CRM', 'Match calls to open opportunities and create leads from conversations.'],
    ['helpdesk', 'Hd', 'Helpdesk', 'Find tickets for incoming callers and open new ones from calls.'],
    ['sale', 'Sa', 'Sales', 'See the sales orders associated with a caller.'],
    ['project', 'Pr', 'Project', 'Find related tasks and projects when a customer calls.'],
    ['hr', 'Hr', 'HR', 'Identify employee calls using phone numbers in Odoo HR.'],
    ['account', 'Ac', 'Accounting', 'Find open customer invoices while speaking with a caller.'],
  ],
};

// Published folder names and saved page IDs survive package renames.
export const integrations = {
    connect_copilot_freeswitch: {parent: "connect_copilot", label: "FreeSWITCH"},
    connect_telnyx_calendar: {parent: "connect_telnyx", label: "Calendar", legacy: "connect_calendar_telnyx"},
    connect_telnyx_crm: {parent: "connect_telnyx", label: "CRM", legacy: "connect_crm_telnyx"},
    connect_telnyx_crm_product: {parent: "connect_telnyx", label: "RCS Products", legacy: "connect_crm_telnyx_product"},
    connect_telnyx_sale: {parent: "connect_telnyx", label: "Sales", legacy: "connect_sale_telnyx"},
    connect_telnyx_sale_stock: {parent: "connect_telnyx", label: "Inventory", legacy: "connect_sale_stock_telnyx"},
    connect_twilio_crm: {parent: "connect_twilio", label: "CRM", legacy: "connect_crm_twilio"},
    connect_freeswitch_website: {parent: "connect_freeswitch", label: "Phone Widgets"},
    connect_hindsight_sale: {parent: "connect_hindsight", label: "Sales"},
    connect_hr_recruitment: {parent: "connect_hr", label: "Recruitment"},
    connect_sale_subscription: {parent: "connect_sale", label: "Subscriptions"},
    connect_elevenlabs_helpdesk: {parent: "connect_elevenlabs", label: "Helpdesk"},
    connect_elevenlabs_sale: {parent: "connect_elevenlabs", label: "Sales"},
};

const aliases = new Map(Object.entries(integrations)
    .filter(([, info]) => info.legacy).map(([id, info]) => [info.legacy, id]));

export function currentPage(id) {
    if (typeof id !== "string") return;
    const [module, ...path] = id.split("/");
    if (module === "connect_elevenlabs_knowledge") {
        return ["connect_elevenlabs", "knowledge", ...path].join("/");
    }
    return [aliases.get(module) || module, ...path].join("/");
}

// Group only the documents the reader can already open.
export function installedElements(modules) {
    const pending = new Map(modules.map(mod => [mod.id, {...mod, integrations: []}]));
    for (const [id, {parent, label}] of Object.entries(integrations)) {
        const child = pending.get(id);
        if (!child) continue;
        pending.delete(id);
        // A visible integration can have an admin-only parent.
        if (!pending.has(parent)) {
            pending.set(parent, {id: parent, pages: child.pages, integrations: [], childOnly: true});
        }
        pending.get(parent).integrations.push({...child, label});
    }
    const ordered = [];
    for (const [family, entries] of Object.entries(families)) {
        for (const [key, symbol, label, description] of entries) {
            const id = key === "connect" ? key : "connect_" + key;
            if (pending.has(id)) {
                ordered.push({...pending.get(id), family, symbol, label, description});
                pending.delete(id);
            }
        }
    }
    for (const mod of pending.values()) {
        ordered.push({...mod, family: "apps", symbol: "M" + (ordered.length + 1),
            label: mod.title, description: ""});
    }
    const byId = new Map(ordered.map(mod => [mod.id, mod]));
    for (const mod of ordered) {
        mod.dependencies = (mod.requires || []).map(id => byId.get(id)).filter(Boolean);
    }
    return ordered;
}
