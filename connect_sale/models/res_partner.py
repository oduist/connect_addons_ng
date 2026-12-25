from odoo import _
from odoo import models


class Partner(models.Model):
    _inherit = 'res.partner'

    def _connect_document_types(self):
        types = super()._connect_document_types()
        types['sales'] = {
            'model': 'sale.order', 'sequence': 30,
            'label': _('Sales'), 'create': _('New quotation'),
        }
        return types
