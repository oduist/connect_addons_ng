from odoo import models
from odoo.http import request


class IrHttp(models.AbstractModel):
    _inherit = 'ir.http'

    def session_info(self):
        info = super().session_info()
        if self.env.user._is_internal():
            info['connect_telnyx_shortcuts'] = self.env['connect.settings']._telnyx_shortcuts()
        return info

    @classmethod
    def _pre_dispatch(cls, rule, args):
        result = super()._pre_dispatch(rule, args)
        httprequest = request.httprequest
        if (httprequest.method == 'POST' and
                httprequest.path.startswith('/telnyx/webhook/')):
            httprequest.environ['connect_telnyx.raw_body'] = (
                httprequest.get_data(cache=True)
            )
        return result
