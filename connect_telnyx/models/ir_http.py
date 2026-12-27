from odoo import models


class IrHttp(models.AbstractModel):
    _inherit = 'ir.http'

    def session_info(self):
        info = super().session_info()
        if self.env.user._is_internal():
            info['connect_telnyx_shortcuts'] = self.env['connect.settings']._telnyx_shortcuts()
        return info
