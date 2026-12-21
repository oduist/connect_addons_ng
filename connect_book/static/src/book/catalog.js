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
    ['memory', 'Me', 'Customer Memory', 'Bring context from earlier conversations into each customer record.'],
    ['memory_sale', 'Ms', 'Sales Memory', 'Add sales, invoices and payment history to customer memory.'],
  ],
  agents: [
    ['elevenlabs', 'El', 'ElevenLabs', 'Answer calls with a voice agent, use Odoo tools and transfer callers to staff.'],
    ['elevenlabs_helpdesk', 'Eh', 'ElevenLabs Helpdesk', 'Let voice agents find, create and update support tickets during a call.'],
    ['elevenlabs_knowledge', 'Ek', 'ElevenLabs Knowledge', 'Sync documents from ElevenLabs and choose which ones each agent can use.'],
    ['elevenlabs_sale', 'Es', 'ElevenLabs Sales', 'Let an ElevenLabs agent look up products, create orders and check order status.'],
    ['dograh', 'Dg', 'Dograh', 'Route FreeSWITCH calls to Dograh voice agents.'],
    ['pipecat', 'Pc', 'Pipecat', 'Choose speech and language models for a self-hosted FreeSWITCH voice agent.'],
  ],
  apps: [
    ['crm', 'Cr', 'CRM', 'Match calls to open opportunities and create leads from conversations.'],
    ['crm_twilio', 'Ct', 'Twilio CRM', 'Route incoming Twilio messages to CRM leads.'],
    ['crm_telnyx', 'Cx', 'Telnyx CRM', 'Save confirmed details from Telnyx conversations to the right lead.'],
    ['crm_telnyx_product', 'Rc', 'RCS Products', 'Share product offers from CRM and capture customer replies.'],
    ['calendar_telnyx', 'Ca', 'Telnyx Calendar', 'Let a Telnyx assistant book confirmed appointments on staff calendars.'],
    ['helpdesk', 'Hd', 'Helpdesk', 'Find tickets for incoming callers and open new ones from calls.'],
    ['sale', 'Sa', 'Sales', 'See the sales orders associated with a caller.'],
    ['sale_telnyx', 'St', 'Telnyx Sales', 'Let callers check a product price or an authorized order status by phone.'],
    ['sale_stock_telnyx', 'Iv', 'Telnyx Inventory', 'Check warehouse availability and delivery progress during a call.'],
    ['sale_subscription', 'Su', 'Subscriptions', 'View recurring orders and create subscriptions from the phone panel.'],
    ['project', 'Pr', 'Project', 'Find related tasks and projects when a customer calls.'],
    ['hr', 'Hr', 'HR', 'Identify employee calls using phone numbers in Odoo HR.'],
    ['hr_recruitment', 'Re', 'Recruitment', 'Find a candidate’s applications from the phone interface.'],
    ['account', 'Ac', 'Accounting', 'Find open customer invoices while speaking with a caller.'],
    ['freeswitch_website', 'Wb', 'Phone Widgets', 'Show FreeSWITCH phone availability and opening hours on your website.'],
  ],
};

// Always start with the guides the server authorized for this reader.
export function installedElements(modules) {
    const pending = new Map(modules.map(mod => [mod.id, mod]));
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
