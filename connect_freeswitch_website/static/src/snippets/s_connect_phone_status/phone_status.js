/** @odoo-module **/

import publicWidget from "@web/legacy/js/public/public_widget";

const ConnectPhoneStatus = publicWidget.Widget.extend({
    selector: ".s_connect_phone_status",
    disabledInEditableMode: false,

    start() {
        this.previousChildren = [...this.el.childNodes];
        this.refreshStatus();
        return this._super(...arguments);
    },

    async refreshStatus() {
        const numberId = parseInt(this.el.dataset.numberId || "0", 10);
        if (!numberId || this.isDestroyed()) {
            return;
        }
        try {
            const response = await fetch('/freeswitch/schedule/status/' + numberId);
            const data = response.ok ? await response.json() : null;
            if (this.isDestroyed()) {
                return;
            }
            if (data) {
                this.renderStatus(data);
            } else if (response.status === 404) {
                this.el.replaceChildren(...this.previousChildren);
            }
        } catch {
            // Keep the last successful status during temporary outages.
        }
        if (!this.isDestroyed()) {
            this.refreshTimer = setTimeout(() => this.refreshStatus(), 60000);
        }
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

    destroy() {
        clearTimeout(this.refreshTimer);
        if (this.previousChildren) {
            this.el.replaceChildren(...this.previousChildren);
        }
        this._super(...arguments);
    },
});

publicWidget.registry.connectPhoneStatus = ConnectPhoneStatus;
