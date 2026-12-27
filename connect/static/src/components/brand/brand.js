/** @odoo-module **/

const { Component } = owl;
const { useRef } = owl.hooks;
const { Portal } = owl.misc;
import { useService } from "@web/core/utils/hooks";

export class ConnectBrand extends Component {
    static template = "connect.Brand";
    static components = { Portal };
    static props = ["variant", "onNavigate?"];

    setup() {
        this.dialog = useRef("about");
        this.menu = useService("menu");
    }

    get documentation() {
        // Connect Book is optional. Only offer a menu the user can access.
        return this.menu.getAll().find(item => item.xmlid === "connect_book.menu_connect_documentation");
    }

    openDocumentation() {
        this.dialog.el.close();
        this.props.onNavigate?.();
        if (this.props.variant === "phone") {
            return this.menu.selectMenu(this.documentation);
        }
    }
}
