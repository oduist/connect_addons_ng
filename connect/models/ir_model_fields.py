from odoo import fields, models


class IrModelFields(models.Model):
    _inherit = 'ir.model.fields'

    # Base enumerates the field types before the Connect JSONB field is loaded.
    ttype = fields.Selection(selection_add=[('json', 'JSON')], ondelete={'json': 'cascade'})
