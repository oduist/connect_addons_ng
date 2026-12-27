from odoo import api, models


class IrUiView(models.Model):
    _inherit = 'ir.ui.view'

    @api.model
    def _get_filter_xmlid_query(self):
        # A legacy XML ID in this module would make Odoo validate inherited
        # bridge views before Twilio and the fields on those views are loaded.
        # Keep both external IDs and defer the view to the actual owner.
        return super()._get_filter_xmlid_query() + """
            EXCEPT
            SELECT res_id FROM ir_model_data
             WHERE model = 'ir.ui.view' AND module = 'connect_elevenlabs_twilio'
               AND res_id IN %(res_ids)s
               AND ('connect_elevenlabs_twilio' IN %(modules)s) IS NOT TRUE
        """
