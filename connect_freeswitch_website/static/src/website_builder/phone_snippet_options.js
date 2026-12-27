import { onWillStart } from "@odoo/owl";
import { useService } from "@web/core/utils/hooks";
import { BaseOptionComponent } from "@html_builder/core/utils";
import { Plugin } from "@html_editor/plugin";
import { registry } from "@web/core/registry";

class PhoneOption extends BaseOptionComponent {
    // Restricted editors may not list the phone numbers.
    static groups = ["website.group_website_designer"];

    setup() {
        super.setup();
        const orm = useService("orm");
        onWillStart(async () => {
            this.numbers = await orm.call("connect.freeswitch.number", "website_schedule_numbers", []);
        });
    }
}

export class PhoneStatusOption extends PhoneOption {
    static template = "connect_freeswitch_website.PhoneStatusOption";
    static selector = ".s_connect_phone_status";
}

export class PhoneOpeningHoursOption extends PhoneOption {
    static template = "connect_freeswitch_website.PhoneOpeningHoursOption";
    static selector = ".s_connect_phone_opening_hours";
}

class ConnectPhoneOptionPlugin extends Plugin {
    static id = "connectPhoneOption";
    resources = {
        builder_options: [PhoneStatusOption, PhoneOpeningHoursOption],
        dropzone_selector: {
            selector: ".s_connect_phone_status, .s_connect_phone_opening_hours",
            dropNear: "p, h1, h2, h3, blockquote, .card",
        },
    };
}

registry
    .category("website-plugins")
    .add(ConnectPhoneOptionPlugin.id, ConnectPhoneOptionPlugin);
