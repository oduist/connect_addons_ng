/** @odoo-module **/

import dialogs from "web.view_dialogs";

const { onMounted, onWillUnmount } = owl.hooks;

// Let Odoo 15 own form creation, record selection and access checks.
class LegacyDialog extends owl.Component {
    static template = owl.tags.xml`<span/>`;
    setup() {
        onMounted(() => {
            const props = this.props;
            this.dialog = new this.constructor.Dialog(null, {
                title: props.title, res_model: props.resModel, res_id: props.resId,
                domain: props.domain, context: props.context, disable_multiple_selection: !props.multiSelect,
                no_create: props.noCreate,
                on_selected: rows => props.onSelected(rows.map(row => row.id)),
                on_saved: row => props.onRecordSaved({resId: row.res_id, data: row.data}),
            });
            this.dialog.on("closed", this, () => props.close());
            this.dialog.open();
        });
        onWillUnmount(() => this.dialog?.destroy());
    }
}
export class FormViewDialog extends LegacyDialog {
    static Dialog = dialogs.FormViewDialog;
}
export class SelectCreateDialog extends LegacyDialog {
    static Dialog = dialogs.SelectCreateDialog;
}
