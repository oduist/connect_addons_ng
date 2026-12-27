/** @odoo-module **/

import publicWidget from "web.public.widget";

publicWidget.registry.ConnectPhoneStatus = publicWidget.Widget.extend({
    selector: ".s_connect_phone_status",
    disabledInEditableMode: false,

    destroy() {
        this.cleanup?.();
        return this._super(...arguments);
    },

    async start() {
        await this._super(...arguments);
        if (this.isDestroyed()) return;
        const numberId = parseInt(this.el.dataset.numberId || "0", 10);
        if (!numberId) {
            return;
        }
        const original = [...this.el.childNodes];
        let timer;
        const refresh = async () => {
            try {
                const response = await fetch(`/freeswitch/schedule/status/${numberId}`);
                if (response.ok) {
                    const data = await response.json();
                    if (!this.isDestroyed()) this.renderStatus(data);
                } else if (!this.isDestroyed() && response.status === 404) {
                    this.el.replaceChildren(...original);
                }
            } catch {
                // Preserve the last successful status during temporary outages.
            }
            if (!this.isDestroyed()) timer = setTimeout(refresh, 60000);
        };
        this.cleanup = () => {
            clearTimeout(timer);
            this.el.replaceChildren(...original);
        };
        refresh();
    },

    renderStatus(data) {
        const dataset = this.el.dataset;
        const parts = [];

        let numberEl;
        if (dataset.linkPhone === "true") {
            numberEl = document.createElement("a");
            numberEl.href = "tel:" + data.phone_number.replace(/[^+\d]/g, "");
            numberEl.textContent = data.phone_number;
        } else {
            numberEl = document.createElement("span");
            numberEl.textContent = data.phone_number;
        }
        parts.push(numberEl);

        let statusEl;
        const statusText = data.available ? "\u{1F7E2}" : "\u{1F534}";
        if (dataset.linkPage) {
            statusEl = document.createElement("a");
            statusEl.href = dataset.linkPage;
            statusEl.classList.add("text-decoration-none");
            statusEl.textContent = statusText;
        } else {
            statusEl = document.createElement("span");
            statusEl.textContent = statusText;
        }
        parts.push(document.createTextNode(" "), statusEl);

        if (dataset.showTime === "true" && data.status_text) {
            parts.push(document.createTextNode(` (${data.status_text})`));
        }

        this.el.replaceChildren(...parts);
    },
});
