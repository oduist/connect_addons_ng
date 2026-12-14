import { Interaction } from "@web/public/interaction";
import { registry } from "@web/core/registry";

export class ConnectPhoneStatus extends Interaction {
    static selector = ".s_connect_phone_status";

    start() {
        const numberId = parseInt(this.el.dataset.numberId || "0", 10);
        if (!numberId) {
            return;
        }
        const original = [...this.el.childNodes];
        let timer;
        const refresh = async () => {
            try {
                const response = await this.waitFor(
                    fetch(`/freeswitch/schedule/status/${numberId}`)
                );
                if (response.ok) {
                    this.renderStatus(await this.waitFor(response.json()));
                } else if (response.status === 404) {
                    this.el.replaceChildren(...original);
                }
            } catch {
                // Preserve the last successful status during temporary outages.
            }
            timer = setTimeout(refresh, 60000);
        };
        this.registerCleanup(() => {
            clearTimeout(timer);
            this.el.replaceChildren(...original);
        });
        refresh();
    }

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
    }
}

registry
    .category("public.interactions")
    .add("connect_freeswitch_website.phone_status", ConnectPhoneStatus);
