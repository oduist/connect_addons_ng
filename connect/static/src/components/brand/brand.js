/** @odoo-module **/

import { Component, Portal, signal, t, useProps } from "@odoo/owl";
import { useService } from "@web/core/utils/hooks";

export class ConnectBrand extends Component {
    static template = "connect.Brand";
    static components = { Portal };
    props = useProps({ variant: t.string(), onNavigate: t.function().optional() });

    setup() {
        this.dialog = signal.ref();
        this.menu = useService("menu");
    }

    get documentation() {
        // Connect Book is optional. Only offer a menu the user can access.
        return this.menu.getAll().find(item => item.xmlid === "connect_book.menu_connect_documentation");
    }

    openDocumentation() {
        this.dialog().close();
        this.props.onNavigate?.();
        if (this.props.variant === "phone") {
            return this.menu.selectMenu(this.documentation);
        }
    }
}
