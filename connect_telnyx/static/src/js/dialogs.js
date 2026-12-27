/** @odoo-module **/

import { Dialog } from "@web/core/dialog/dialog"
import { _t } from "@web/core/l10n/translation"

// The confirmation of Odoo 15 has no custom button label and hides Cancel without a handler.
export class ConfirmationDialog extends Dialog {
    static bodyTemplate = "connect_telnyx.ConfirmationBody"
    static footerTemplate = "connect_telnyx.ConfirmationFooter"
    static size = "modal-md"
    static props = {
        close: Function, title: String, body: String, confirmLabel: {type: String, optional: true},
        confirm: Function, cancel: {type: Function, optional: true}, dismiss: {type: Function, optional: true},
    }

    setup() {
        super.setup()
        this.title = this.props.title
        this.confirmLabel = this.props.confirmLabel || _t("Ok")
    }

    confirm() {
        this.props.confirm()
        this.props.close()
    }

    cancel() {
        this.props.cancel?.()
        this.props.close()
    }

    // The close button and the Escape key.
    close() {
        (this.props.dismiss || this.props.cancel)?.()
        this.props.close()
    }
}
