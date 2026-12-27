/** @odoo-module **/

import AbstractField from "web.AbstractFieldOwl";
import fieldRegistry from "web.field_registry_owl";
import dialogs from "web.view_dialogs";
import { ConnectEventBus } from "@connect/utils/event_bus";

const { xml } = owl.tags;
export const standardFieldProps = { name: String, record: Object, readonly: Boolean };

export function registerField(name, definition) {
    class Field extends AbstractField {
        static template = xml`<div><Editor record="editor" name="name" readonly="mode === 'readonly'"/></div>`;
        static components = { Editor: definition.component };
        static supportedFieldTypes = definition.supportedTypes;
        bus = new ConnectEventBus();

        get editor() {
            return {
                model: { bus: this.bus }, resModel: this.record.model,
                resId: this.record.res_id, data: this.record.data,
                update: changes => this._setValue(changes[this.name]),
                load: () => this.trigger("reload"),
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
        new dialogs.SelectCreateDialog(null, {
            res_model: this.props.resModel, title: this.props.fieldString,
            domain: this.props.getDomain(), no_create: true,
            disable_multiple_selection: true, on_selected: this.props.update,
        }).open();
    }
}
