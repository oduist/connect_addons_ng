from odoo import models


class Partner(models.Model):
    _inherit = 'res.partner'

    def _connect_document_types(self):
        types = super()._connect_document_types()
        types['sales'] = {
            'bridge': 'connect_sale', 'model': 'sale.order', 'sequence': 30,
            'label': self.env._('Sales'), 'create': self.env._('New quotation'),
        }
        return types
