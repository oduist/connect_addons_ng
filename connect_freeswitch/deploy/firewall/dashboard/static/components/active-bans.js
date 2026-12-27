import { LitElement, html, css } from "lit";

function fmt(seconds) {
    if (seconds == null || seconds <= 0) return "—";
    let s = seconds;
    const h = Math.floor(s / 3600); s -= h * 3600;
    const m = Math.floor(s / 60); s -= m * 60;
    return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

class ActiveBans extends LitElement {
    static styles = css`
        :host { display: block; }
        table { width: 100%; border-collapse: collapse; font-size: 14px; }
        th, td { text-align: left; padding: 6px 10px; border-bottom: 1px solid #334155; }
        th { color: #94a3b8; font-weight: 500; font-size: 12px; }
        button {
            background: transparent;
            color: #38bdf8;
            border: 1px solid #38bdf8;
            border-radius: 4px;
            padding: 2px 8px;
            font-size: 12px;
            cursor: pointer;
        }
        button:hover { background: rgba(56, 189, 248, 0.1); }
        .empty { color: #94a3b8; padding: 12px; font-size: 13px; }
    `;

    static properties = { items: { state: true } };

    constructor() {
        super();
        this.items = [];
        this._timer = null;
        this._pollTimer = null;
        this._refreshTimer = null;
        this._sse = null;
    }

    connectedCallback() {
        super.connectedCallback();
        this._refresh();
        this._timer = setInterval(() => this._tick(), 1000);
        // A successful login also lifts a ban, without an "unban" event.
        this._pollTimer = setInterval(() => this._refresh(), 30000);
        this._sse = new EventSource("/firewall/events");
        this._sse.addEventListener("auto_ban", () => this._scheduleRefresh());
        this._sse.addEventListener("unban", () => this._scheduleRefresh());
    }

    disconnectedCallback() {
        super.disconnectedCallback();
        clearInterval(this._timer);
        clearInterval(this._pollTimer);
        clearTimeout(this._refreshTimer);
        this._refreshTimer = null;
        if (this._sse) this._sse.close();
    }

    _scheduleRefresh() {
        // Each connect replays recent events, and attacks arrive in bursts:
        // fetch the list once per burst instead of once per event.
        if (this._refreshTimer) return;
        this._refreshTimer = setTimeout(() => {
            this._refreshTimer = null;
            this._refresh();
        }, 500);
    }

    async _refresh() {
        try {
            const r = await fetch("/firewall/api/bans");
            if (!r.ok) throw new Error(`HTTP ${r.status}`);
            this.items = await r.json();
        } catch (_) { /* keep last data */ }
    }

    _tick() {
        // Re-render so the countdown updates without re-fetching.
        // A zero timeout from ipset means "permanent"; anything that counts
        // down to zero has just expired in the kernel.
        this.items = this.items
            .map(e => (e.timeout ? { ...e, timeout: e.timeout - 1, expires: true } : e))
            .filter(e => !e.expires || e.timeout > 0);
    }

    async _unban(ip) {
        try {
            const r = await fetch(`/firewall/api/bans/${encodeURIComponent(ip)}`, { method: "DELETE" });
            if (!r.ok) throw new Error(`HTTP ${r.status}`);
            if (!(await r.json()).removed) throw new Error("the IP was not removed");
        } catch (e) {
            alert(`Could not unban ${ip}: ${e.message}`);
        }
        this._refresh();
    }

    render() {
        if (!this.items.length) {
            return html`<div class="empty">No active auto-bans.</div>`;
        }
        return html`
            <table>
                <thead>
                    <tr><th>IP</th><th>TTL</th><th>Comment</th><th></th></tr>
                </thead>
                <tbody>
                    ${this.items.map(item => html`
                        <tr>
                            <td>${item.entry}</td>
                            <td>${fmt(item.timeout)}</td>
                            <td>${item.comment || ""}</td>
                            <td><button @click=${() => this._unban(item.entry)}>Unban</button></td>
                        </tr>
                    `)}
                </tbody>
            </table>
        `;
    }
}

customElements.define("active-bans", ActiveBans);
