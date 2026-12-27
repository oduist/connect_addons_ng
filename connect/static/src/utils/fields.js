/** @odoo-module **/

import AbstractField from "web.AbstractFieldOwl";
import fieldRegistry from "web.field_registry_owl";
import dialogs from "web.view_dialogs";
import rootWidget from "root.widget";
import { webClient } from "@connect/utils/client";
import { ConnectEventBus } from "@connect/utils/event_bus";

const { useSubEnv } = owl.hooks;
const { xml } = owl.tags;
export const standardFieldProps = { name: String, record: Object, readonly: Boolean };

export function registerField(name, definition) {
    class Field extends AbstractField {
        static template = xml`<div><Editor record="editor" name="name" readonly="mode === 'readonly'"/></div>`;
        static components = { Editor: definition.component };
        static supportedFieldTypes = definition.supportedTypes;
        bus = new ConnectEventBus();

        setup() {
            super.setup();
            // Legacy form views do not offer orm, dialog or notification.
            useSubEnv({ services: webClient.services });
        }

        /** Change the field itself, or other fields of the same record. */
        updateRecord(changes) {
            if (this.name in changes) return this._setValue(changes[this.name]);
            return new Promise((resolve, reject) => this.trigger("field-changed", {
                dataPointID: this.dataPointId, changes, viewType: this.viewType, notifyChange: true,
                onSuccess: resolve, onFailure: reject,
            }));
        }

        get editor() {
            return {
                model: { bus: this.bus }, resModel: this.record.model,
                resId: this.record.res_id, data: this.record.data,
                update: changes => this.updateRecord(changes),
                load: () => this.trigger("reload"),
                // A legacy field cannot see unsaved changes. A form that is
                // being edited may have some.
                isDirty: () => this.mode === "edit",
            };
        }

        async commitChanges() {
            const proms = [];
            this.bus.trigger("NEED_LOCAL_CHANGES", { proms });
            await Promise.all(proms);
            return super.commitChanges();
        }
    }
    fieldRegistry.add(name, Field);
}

export class Many2XAutocomplete extends owl.Component {
    static template = xml`<div class="input-group">
        <button type="button" class="btn btn-light" t-on-click="select" t-esc="props.value || props.placeholder"/>
        <button t-if="props.value" type="button" class="btn btn-link" t-on-click="clear">×</button>
    </div>`;
    clear() {
        this.props.update([]);
    }
    select() {
        // A dialog without a parent cannot load its views.
        new dialogs.SelectCreateDialog(rootWidget, {
            res_model: this.props.resModel, title: this.props.fieldString,
            domain: this.props.getDomain(), no_create: true,
            disable_multiple_selection: true, on_selected: this.props.update,
        }).open();
    }
}
