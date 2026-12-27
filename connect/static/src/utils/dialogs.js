/** @odoo-module **/

import dialogs from "web.view_dialogs";
import rootWidget from "root.widget";

// The dialog service of Odoo 15 accepts Dialog subclasses only. Record forms and
// selection lists are legacy dialogs, and one without a parent cannot load its views.
export function openFormDialog({ title, resModel, resId, context, onRecordSaved }) {
    return new dialogs.FormViewDialog(rootWidget, {
        title, res_model: resModel, res_id: resId, context, disable_multiple_selection: true,
        on_saved: record => onRecordSaved?.({ resId: record.res_id, data: record.data }),
    }).open();
}

export function openSelectDialog({ title, resModel, domain, context, multiSelect, noCreate, onSelected }) {
    return new dialogs.SelectCreateDialog(rootWidget, {
        title, res_model: resModel, domain, context, no_create: noCreate,
        disable_multiple_selection: !multiSelect,
        on_selected: records => onSelected(records.map(record => record.id)),
    }).open();
}
