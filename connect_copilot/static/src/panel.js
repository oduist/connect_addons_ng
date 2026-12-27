/** @odoo-module **/

import { Component, onWillDestroy, useState } from "@odoo/owl";
import { useService } from "@web/core/utils/hooks";
import { _t } from "@web/core/l10n/translation";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";

export class Copilot extends Component {
    static template = "connect_copilot.Panel";
    static props = { provider: String, leg: String };

    setup() {
        this.dialog = useService("dialog");
        // Cleanup must work even when a pending start completes after unmount.
        const orm = this.env.services.orm;
        const { provider, leg } = this.props;
        this.rpc = (method, ...args) => orm.call("connect.channel", method, [provider, leg, ...args]);
        this.state = useState({ busy: false, active: false, error: false, uncertain: false, data: {} });
        onWillDestroy(() => {
            this.destroyed = true;
            this.closeDialog?.();
            this.stop();
        });
    }

    confirm() {
        this.closeDialog = this.dialog.add(ConfirmationDialog, {
            title: _t("Start AI Copilot?"),
            body: _t("Both voices will be sent to Deepgram and text to OpenAI. Confirm that everyone has agreed. Stop before a transfer or a sensitive discussion."),
            confirmLabel: _t("Everyone agreed · Start"),
            confirm: () => this.start(),
        });
    }

    async start() {
        if (this.destroyed || this.state.busy || this.handle) return;
        this.state.busy = true;
        this.state.error = false;
        this.state.uncertain = false;
        try {
            this.handle = await this.rpc("copilot_start", true);
            if (this.destroyed) return this.stop();
            this.state.active = true;
            this.refresh();
        } catch {
            this.state.error = true;
        } finally {
            this.state.busy = false;
        }
    }

    async refresh() {
        const handle = this.handle;
        try {
            const data = await this.rpc("copilot_session", handle);
            if (handle !== this.handle) return;
            this.state.data = data;
            this.timer = setTimeout(() => this.refresh(), 1200);
        } catch {
            if (handle !== this.handle) return;
            this.state.error = true;
            this.stop();
        }
    }

    async stop() {
        clearTimeout(this.timer);
        const handle = this.handle;
        if (!handle) return;
        this.handle = null;
        Object.assign(this.state, { active: false, data: {}, busy: true });
        try {
            this.state.uncertain = !await this.rpc("copilot_session", handle, true);
        } catch {
            this.state.uncertain = true;
        } finally {
            this.state.busy = false;
        }
    }
}
