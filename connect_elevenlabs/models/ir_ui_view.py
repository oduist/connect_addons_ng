from odoo import models
from odoo.tools import SQL


class IrUiView(models.Model):
    _inherit = 'ir.ui.view'

    def _get_filter_xmlid_query(self, *, modules):
        query = super()._get_filter_xmlid_query(modules=modules)
        # A legacy XML ID in this module would make Odoo validate inherited
        # bridge views before Twilio and the fields on those views are loaded.
        # Keep both external IDs and defer the view to the actual owner.
        if 'connect_elevenlabs_twilio' in modules:
            return query
        return SQL("""
            %s EXCEPT
            SELECT res_id FROM ir_model_data
             WHERE model = 'ir.ui.view' AND module = 'connect_elevenlabs_twilio'
               AND res_id IN %s
        """, query, self._ids)
