/** @odoo-module **/

const { useState } = owl.hooks;
import { Dialog } from "@web/core/dialog/dialog";
import { registry } from "@web/core/registry";
import { _t } from "@web/core/l10n/translation";
import { useService } from "@web/core/utils/hooks";

export class TelnyxAccountChange extends Dialog {
    static bodyTemplate = "connect_telnyx.AccountChange";
    static footerTemplate = "connect_telnyx.AccountChangeFooter";
    static size = "modal-md";
    static props = { close: Function };

    setup() {
        super.setup();
        this.orm = useService("orm");
        this.action = useService("action");
        this.state = useState({
            key: "", publicKey: "", preview: null, confirmed: false, busy: false,
            error: "", result: null,
        });
        this.title = _t("Change Telnyx Account");
    }

    // The close button and the Escape key.
    close() {
        if (!this.state.busy) {
            this.state.result ? this.finish() : this.props.close();
        }
    }

    async submit() {
        const state = this.state;
        if (state.busy || (state.preview?.switching && !state.confirmed)) {
            return;
        }
        state.busy = true;
        state.error = "";
        try {
            const args = [state.key, state.publicKey];
            if (state.preview) {
                args.push(state.preview);
            }
            const data = await this.orm.call("connect.settings", "telnyx_change_account", args, {
                confirmed: state.confirmed,
            });
            if (state.preview) {
                state.key = state.publicKey = "";
                state.result = data;
            } else {
                state.preview = data;
            }
        } catch (error) {
            state.confirmed = false;
            state.error = error.data?.name === "odoo.exceptions.ValidationError"
                ? error.data.message
                : _t("Could not confirm the result. Refresh Telnyx Settings before retrying.");
        } finally {
            state.busy = false;
        }
    }

    back() {
        this.state.preview = null;
        this.state.confirmed = false;
        this.state.error = "";
    }

    finish() {
        this.props.close();
        this.action.doAction({ type: "ir.actions.client", tag: "reload" });
    }
}

registry.category("actions").add("connect_telnyx.change_account", (env) => {
    env.services.dialog.add(TelnyxAccountChange);
});
